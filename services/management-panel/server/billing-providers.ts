// Billing provider abstraction: OSS users choose their provider.
// Implementations register via env; no provider is assumed.
// Supported shapes: Stripe, PayPal, manual/invoice, none.
export interface BillingProvider {
  name: string;
  createCheckout(amountCents: number, currency: string, description: string): Promise<{ url: string }>;
  verifyWebhook(body: string, signature: string): Promise<boolean>;
}

class ManualProvider implements BillingProvider {
  name = 'manual';
  async createCheckout(amountCents: number, currency: string, description: string) {
    return { url: `/billing/manual?amount=${amountCents}&currency=${currency}&desc=${encodeURIComponent(description)}` };
  }
  async verifyWebhook() { return false; }
}

class StripeProvider implements BillingProvider {
  name = 'stripe';
  constructor(private secretKey: string) {}
  async createCheckout(amountCents: number, currency: string, description: string) {
    const res = await fetch('https://api.stripe.com/v1/checkout/sessions', {
      method: 'POST',
      headers: { Authorization: `Bearer ${this.secretKey}`, 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({
        mode: 'payment',
        'line_items[0][price_data][currency]': currency.toLowerCase(),
        'line_items[0][price_data][unit_amount]': String(amountCents),
        'line_items[0][price_data][product_data][name]': description,
        'line_items[0][quantity]': '1',
        success_url: process.env.BILLING_SUCCESS_URL || 'http://localhost:5173/billing/success',
        cancel_url: process.env.BILLING_CANCEL_URL || 'http://localhost:5173/billing/cancel',
      }),
    });
    const data: any = await res.json();
    if (!res.ok) throw new Error(data?.error?.message || 'stripe checkout failed');
    return { url: data.url };
  }
  async verifyWebhook(body: string, signature: string) {
    const secret = process.env.STRIPE_WEBHOOK_SECRET || '';
    if (!secret) return false;
    const { createHmac, timingSafeEqual } = await import('node:crypto');
    const parts = Object.fromEntries(signature.split(',').map((kv) => kv.split('=')));
    const expected = createHmac('sha256', secret).update(`${parts.t}.${body}`).digest('hex');
    try { return timingSafeEqual(Buffer.from(expected), Buffer.from(parts.v1 || '')); } catch { return false; }
  }
}

class PayPalProvider implements BillingProvider {
  name = 'paypal';
  constructor(private clientId: string, private secret: string) {}
  async createCheckout(amountCents: number, currency: string, description: string) {
    const auth = Buffer.from(`${this.clientId}:${this.secret}`).toString('base64');
    const tokenRes = await fetch('https://api-m.paypal.com/v1/oauth2/token', {
      method: 'POST',
      headers: { Authorization: `Basic ${auth}`, 'Content-Type': 'application/x-www-form-urlencoded' },
      body: 'grant_type=client_credentials',
    });
    const token: any = await tokenRes.json();
    const res = await fetch('https://api-m.paypal.com/v2/checkout/orders', {
      method: 'POST',
      headers: { Authorization: `Bearer ${token.access_token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({
        intent: 'CAPTURE',
        purchase_units: [{ amount: { currency_code: currency.toUpperCase(), value: (amountCents / 100).toFixed(2) }, description }],
      }),
    });
    const data: any = await res.json();
    const approve = data.links?.find((l: any) => l.rel === 'approve');
    if (!approve) throw new Error('paypal checkout failed');
    return { url: approve.href };
  }
  async verifyWebhook() { return false; }
}

export function getBillingProvider(): BillingProvider {
  const choice = (process.env.BILLING_PROVIDER || 'manual').toLowerCase();
  if (choice === 'stripe' && process.env.STRIPE_SECRET_KEY) return new StripeProvider(process.env.STRIPE_SECRET_KEY);
  if (choice === 'paypal' && process.env.PAYPAL_CLIENT_ID && process.env.PAYPAL_SECRET) {
    return new PayPalProvider(process.env.PAYPAL_CLIENT_ID, process.env.PAYPAL_SECRET);
  }
  return new ManualProvider();
}

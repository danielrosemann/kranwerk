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
  private secretKey: string;
  constructor(secretKey: string) { this.secretKey = secretKey; }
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
    if (!secret || !signature) return false;
    const { createHmac, timingSafeEqual } = await import('node:crypto');
    // Stripe-Signature: t=<unix>,v1=<hex>[,v1=<hex>...] — during secret
    // rotation several v1 values are present; any match counts.
    let timestamp = NaN;
    const candidates: string[] = [];
    for (const part of signature.split(',')) {
      const eq = part.indexOf('=');
      if (eq < 0) continue;
      const key = part.slice(0, eq).trim();
      const value = part.slice(eq + 1).trim();
      if (key === 't') timestamp = Number(value);
      if (key === 'v1' && value) candidates.push(value);
    }
    if (!Number.isFinite(timestamp) || candidates.length === 0) return false;
    // Replay window: reject events older/newer than 5 minutes (Stripe default).
    if (Math.abs(Date.now() / 1000 - timestamp) > 300) return false;
    const expected = Buffer.from(createHmac('sha256', secret).update(`${timestamp}.${body}`).digest('hex'));
    return candidates.some((candidate) => {
      const given = Buffer.from(candidate);
      return given.length === expected.length && timingSafeEqual(expected, given);
    });
  }
}

class PayPalProvider implements BillingProvider {
  name = 'paypal';
  private clientId: string;
  private secret: string;
  constructor(clientId: string, secret: string) { this.clientId = clientId; this.secret = secret; }
  async createCheckout(amountCents: number, currency: string, description: string) {
    const auth = Buffer.from(`${this.clientId}:${this.secret}`).toString('base64');
    const tokenRes = await fetch('https://api-m.paypal.com/v1/oauth2/token', {
      method: 'POST',
      headers: { Authorization: `Basic ${auth}`, 'Content-Type': 'application/x-www-form-urlencoded' },
      body: 'grant_type=client_credentials',
    });
    const token: any = await tokenRes.json().catch(() => null);
    if (!tokenRes.ok || !token?.access_token) throw new Error('paypal auth failed');
    const res = await fetch('https://api-m.paypal.com/v2/checkout/orders', {
      method: 'POST',
      headers: { Authorization: `Bearer ${token.access_token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({
        intent: 'CAPTURE',
        purchase_units: [{ amount: { currency_code: currency.toUpperCase(), value: (amountCents / 100).toFixed(2) }, description }],
      }),
    });
    const data: any = await res.json().catch(() => null);
    if (!res.ok) throw new Error(data?.message || 'paypal checkout failed');
    const approve = data?.links?.find((l: any) => l.rel === 'approve');
    if (!approve?.href) throw new Error('paypal checkout failed');
    return { url: approve.href };
  }
  async verifyWebhook() { return false; }
}

export function getBillingProvider(): BillingProvider {
  const choice = (process.env.BILLING_PROVIDER || 'manual').toLowerCase();
  if (choice === 'manual') return new ManualProvider();
  if (choice === 'stripe') {
    if (!process.env.STRIPE_SECRET_KEY) throw new Error('BILLING_PROVIDER=stripe but STRIPE_SECRET_KEY is not set');
    return new StripeProvider(process.env.STRIPE_SECRET_KEY);
  }
  if (choice === 'paypal') {
    if (!process.env.PAYPAL_CLIENT_ID || !process.env.PAYPAL_SECRET) {
      throw new Error('BILLING_PROVIDER=paypal but PAYPAL_CLIENT_ID/PAYPAL_SECRET are not set');
    }
    return new PayPalProvider(process.env.PAYPAL_CLIENT_ID, process.env.PAYPAL_SECRET);
  }
  throw new Error(`unknown BILLING_PROVIDER: ${choice}`);
}

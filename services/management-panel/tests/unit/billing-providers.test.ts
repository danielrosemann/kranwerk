import assert from 'node:assert/strict';
import { createHmac } from 'node:crypto';
import { describe, it } from 'node:test';
import { getBillingProvider } from '../../server/billing-providers.ts';

const SECRET = 'whsec_test';
process.env.BILLING_PROVIDER = 'stripe';
process.env.STRIPE_SECRET_KEY = 'sk_test';
process.env.STRIPE_WEBHOOK_SECRET = SECRET;
const provider = getBillingProvider();
const body = '{"id":"evt_1"}';
const sign = (t: number, secret = SECRET) =>
  createHmac('sha256', secret).update(`${t}.${body}`).digest('hex');

describe('stripe webhook verification', () => {
  it('accepts a fresh valid signature', async () => {
    const t = Math.floor(Date.now() / 1000);
    assert.equal(await provider.verifyWebhook(body, `t=${t},v1=${sign(t)}`), true);
  });
  it('accepts any of several v1 signatures (secret rotation)', async () => {
    const t = Math.floor(Date.now() / 1000);
    assert.equal(await provider.verifyWebhook(body, `t=${t},v1=${'0'.repeat(64)},v1=${sign(t)}`), true);
  });
  it('rejects tampered body and wrong secret', async () => {
    const t = Math.floor(Date.now() / 1000);
    assert.equal(await provider.verifyWebhook('{"id":"evt_2"}', `t=${t},v1=${sign(t)}`), false);
    assert.equal(await provider.verifyWebhook(body, `t=${t},v1=${sign(t, 'whsec_other')}`), false);
  });
  it('rejects missing and stale timestamps (replay)', async () => {
    const stale = Math.floor(Date.now() / 1000) - 3600;
    assert.equal(await provider.verifyWebhook(body, `v1=${sign(stale)}`), false);
    assert.equal(await provider.verifyWebhook(body, `t=${stale},v1=${sign(stale)}`), false);
    assert.equal(await provider.verifyWebhook(body, ''), false);
  });
});

describe('paypal checkout error handling', () => {
  const realFetch = globalThis.fetch;
  const paypal = () => {
    process.env.BILLING_PROVIDER = 'paypal';
    process.env.PAYPAL_CLIENT_ID = 'id';
    process.env.PAYPAL_SECRET = 'secret';
    return getBillingProvider();
  };
  const json = (status: number, body: unknown) =>
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

  it('fails on OAuth error without creating an order', async () => {
    let calls = 0;
    globalThis.fetch = async () => { calls += 1; return json(401, { error: 'invalid_client' }); };
    await assert.rejects(paypal().createCheckout(100, 'EUR', 'x'), /paypal auth failed/);
    assert.equal(calls, 1);
    globalThis.fetch = realFetch;
  });
  it('fails on order error and missing approval link', async () => {
    globalThis.fetch = async (url: any) =>
      String(url).includes('oauth2') ? json(200, { access_token: 'tok' }) : json(422, { message: 'bad amount' });
    await assert.rejects(paypal().createCheckout(100, 'EUR', 'x'), /bad amount/);
    globalThis.fetch = async (url: any) =>
      String(url).includes('oauth2') ? json(200, { access_token: 'tok' }) : json(201, { links: [] });
    await assert.rejects(paypal().createCheckout(100, 'EUR', 'x'), /paypal checkout failed/);
    globalThis.fetch = realFetch;
  });
  it('returns the approval URL on success', async () => {
    globalThis.fetch = async (url: any) =>
      String(url).includes('oauth2')
        ? json(200, { access_token: 'tok' })
        : json(201, { links: [{ rel: 'approve', href: 'https://paypal.example/approve' }] });
    assert.deepEqual(await paypal().createCheckout(100, 'EUR', 'x'), { url: 'https://paypal.example/approve' });
    globalThis.fetch = realFetch;
  });
});

describe('provider configuration fail-fast', () => {
  it('unknown or incomplete provider config throws instead of silent manual', () => {
    process.env.BILLING_PROVIDER = 'strpie';
    assert.throws(() => getBillingProvider(), /unknown BILLING_PROVIDER/);
    process.env.BILLING_PROVIDER = 'stripe';
    delete process.env.STRIPE_SECRET_KEY;
    assert.throws(() => getBillingProvider(), /STRIPE_SECRET_KEY/);
    process.env.BILLING_PROVIDER = 'paypal';
    delete process.env.PAYPAL_SECRET;
    assert.throws(() => getBillingProvider(), /PAYPAL/);
    process.env.BILLING_PROVIDER = 'manual';
    assert.equal(getBillingProvider().name, 'manual');
  });
});

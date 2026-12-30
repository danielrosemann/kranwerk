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

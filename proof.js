// The secret this page was opened with. It is taken out of the address and never sent, because the phone can lose the
// Mac while the page stays open, and another app can have the port by the time the page reloads or asks again.
const secret = location.hash.slice(1);
history.replaceState(null, '', location.pathname);

async function prove(message) {
  if (!secret) return '';
  const text = new TextEncoder();
  const key = await crypto.subtle.importKey('raw', text.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const made = await crypto.subtle.sign('HMAC', key, text.encode(message));
  return Array.from(new Uint8Array(made), byte => byte.toString(16).padStart(2, '0')).join('');
}

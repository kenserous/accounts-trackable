'use strict';

function normalise(website, email) {
  const input = website.trim();
  const invalid = new Error('Enter a website such as example.com or an HTTP or HTTPS URL.');
  if (/^[^/]*@|[\\\s]/.test(input)) throw invalid;
  let url;
  try {
    url = new URL(/^https?:\/\//i.test(input) ? input : 'https://' + input);
  } catch {
    throw invalid;
  }
  // Other subdomains can have separate sign-ins, so only strip the www prefix and root dot.
  const domain = url.hostname.replace(/^www\./, '').replace(/\.$/, '');
  const validDomain = value => value.length <= 253 && value.includes('.') &&
    value.split('.').every(label => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label));
  if (url.username || url.password || !validDomain(domain)) throw invalid;

  // Keep plus tags and dots so users can track the exact alias used at registration.
  email = email.trim().toLowerCase();
  const [local, host] = email.split('@');
  if (!/^[^@\s]+@[^@\s]+$/.test(email) || email.length > 254 ||
      local.length > 64 || /^\.|\.$|\.\./.test(local) || !validDomain(host)) {
    throw new Error('Enter a valid email address such as name@example.com.');
  }
  return {website: domain, email};
}

function upsert(records, website, email, id = null) {
  const account = normalise(website, email);
  if (records.some(row => row.id !== id && row.website === account.website && row.email === account.email)) {
    throw new Error('This website is already listed for that email address.');
  }
  if (id === null) {
    return [{...account, id: crypto.randomUUID(), added: new Date().toISOString()}, ...records];
  }
  if (!records.some(row => row.id === id)) throw new Error('This account no longer exists.');
  return records.map(row => row.id === id ? {...row, ...account} : row);
}

if (typeof module !== 'undefined') module.exports = {normalise, upsert};

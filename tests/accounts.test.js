const test = require('node:test')
const assert = require('node:assert/strict')
const { normalise, upsert } = require('../accounts.js')

const email = 'pat+news@example.org'

test('normalises URLs and email while preserving subdomains and plus tags', () => {
  assert.deepEqual(normalise('https://WWW.Shop.Example.com/path?q=1#top', ' PAT+News@Example.org '),
    { website: 'shop.example.com', email })
  assert.equal(normalise('Example.com/login', email).website, 'example.com')
})

test('rejects malformed addresses and unsafe schemes', () => {
  for (const site of ['', 'bad site.com', 'javascript:alert(1)', 'https://']) {
    assert.throws(() => normalise(site, email), site)
  }
  for (const address of ['', 'pat', 'pat@@example.com', 'p at@example.com']) {
    assert.throws(() => normalise('example.com', address), address)
  }
})

test('tracks several addresses per domain and several domains per address', () => {
  const first = upsert([], 'example.com', email)
  const two = upsert(first, 'example.com', 'other@example.org')
  const three = upsert(two, 'example.net', email)
  assert.equal(first.length, 1)
  assert.equal(three.length, 3)
  assert.equal(new Set(three.map(row => row.id)).size, 3)
  for (const row of three) {
    assert.equal(typeof row.id, 'string')
    assert.equal(new Date(row.added).toISOString(), row.added)
  }
  assert.throws(() => upsert(three, 'www.example.com/login', email.toUpperCase()))
})

test('editing preserves identity and date, and rejects collisions or unknown IDs', () => {
  const [original] = upsert([], 'example.com', email)
  const records = upsert([original], 'example.net', email)
  const updated = upsert(records, 'new.example.com', email, original.id)
  assert.equal(updated.length, 2)
  assert.equal(original.website, 'example.com')
  assert.deepEqual(updated.find(row => row.id === original.id),
    { ...original, website: 'new.example.com' })
  assert.throws(() => upsert(records, 'example.net', email, original.id))
  assert.throws(() => upsert(records, 'example.org', email, 'missing'))
})

// Playwright's Node API client does not use Chromium's .localhost resolver.
const dns = require('node:dns');
const lookup = dns.lookup;
dns.lookup = (name, ...args) => lookup(
  ['staff-progress.localhost', 'owner-progress.localhost'].includes(name) ? '127.0.0.1' : name,
  ...args
);
const asyncLookup = dns.promises.lookup;
dns.promises.lookup = (name, ...args) => asyncLookup(
  ['staff-progress.localhost', 'owner-progress.localhost'].includes(name) ? '127.0.0.1' : name,
  ...args
);

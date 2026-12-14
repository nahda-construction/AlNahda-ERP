// Playwright's APIRequestContext uses Node, outside Chromium's resolver rules.
const dns = require('node:dns');
const lookup = dns.lookup;
dns.lookup = function (name, ...args) {
  if (name === 'staff-progress.localhost' || name === 'owner-progress.localhost') {
    name = '127.0.0.1';
  }
  return lookup(name, ...args);
};
const asyncLookup = dns.promises.lookup;
dns.promises.lookup = function (name, ...args) {
  return asyncLookup(['staff-progress.localhost','owner-progress.localhost'].includes(name) ? '127.0.0.1' : name, ...args);
};

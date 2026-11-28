// Makes the dashboard installable on a phone ("Add to Home screen") and
// nothing more. It has no fetch handler and caches nothing: every request goes
// to the network as before, so a forecast or live lap is never served stale.
self.addEventListener('install', () => self.skipWaiting())
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()))

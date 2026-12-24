# Before real use

This project runs on one laptop with simulated data. Nothing here has been deployed.
This is what would have to change first, most urgent at the top.

**Who may send and read data.** Today anybody who can reach the server can upload as
any device and watch every athlete. That is why both ports are bound to localhost.
- Give each device its own key, store only a hash of it, and tie it to one athlete.
  `athlete_id` must come from the key, not from the request.
- Add a login for coaches and check it on the pages, the history endpoint and both
  WebSockets. The WebSockets also need an `Origin` check.
- Heart rate is health data. Consent, how long it is kept, and deletion need an owner.

**HTTPS.** Put a reverse proxy with a certificate in front of the server and publish only
the proxy. The page already switches to `wss://` when it is loaded over HTTPS. The proxy
must allow WebSockets, limit request size and limit requests per device.

**Secrets.** The database password in `docker-compose.yml` is for local use only. A real
one belongs in a secret store or an untracked file, and the server should use a database
user that cannot change the schema.

**Backups.** Run a daily base backup plus continuous WAL archiving, and rehearse a
restore. Devices delete samples once the server confirms them, so after that Postgres
holds the only copy.

**Schema changes.** The scripts in `db/` run only on an empty volume. Use a migration
tool that records what has been applied.

**Growth.** Samples are kept forever: 1,000 athletes at 1 Hz are 86 million rows a day.
Partition `samples` by time, and archive or drop old partitions.

**More than one server.** The live state is in the memory of one process, so a second
server would show only the uploads it received itself.
- Send all uploads of one athlete to the same server, or publish them to the others, for
  example with Postgres `LISTEN/NOTIFY` or Redis.
- Alerts and totals are already safe: they are saved in Postgres in the same transaction
  as the samples, with the session row locked.

**Watching it.** Add a health check, and alarms for upload errors, p95 latency, disk
space and devices with a growing queue.

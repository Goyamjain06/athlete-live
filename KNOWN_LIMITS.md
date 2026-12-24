# Known limits

Collected while building. The README will use this list.

## Alerts and signal quality

- A heart rate hovering around 180 bpm may never start an alert. Every reading at
  or below 180 resets the 30 second timer, so 179, 181, 179, 181 counts as normal
  however long it lasts.
- All thresholds are demo values tuned on simulated data. They are not medical
  limits.
- Samples that arrive out of order make the server replay the whole session. For 8
  hours of data that takes about 155 ms, and the server handles nothing else
  meanwhile. The device client always uploads in order.

## Device

- While the disk is full, new samples are lost. They are counted in the log, but
  leave no gap in `seq`, only a jump in `recorded_at`.
- The queue needs about 4 MB of free disk for SQLite's write-ahead log.
- One queue file belongs to one athlete. Changing `ATHLETE_ID` without a new file
  makes the server answer 409.
- Rejected samples stay in the device's `rejected` table until someone looks.

## Clocks

- A device clock that runs behind always looks stale. The server cannot tell it
  from a late upload.
- With a device clock that runs ahead, old readings can look live until a backlog
  has finished uploading.

## Server

- No authentication. The ports are bound to localhost for that reason.
- One server process only. The live state is in its memory.
- Samples are kept forever.
- `db/` scripts run only on an empty volume. Later schema changes must be applied
  to an existing database by hand.

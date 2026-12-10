# Club 55 roadmap

What the daily 7:00 a.m. ticket prints today, and what we plan to add.

## Current ticket order

1. Crest, date, Miami weather (Open-Meteo, no key)
2. **The headlines**: three lines, one each for business, Venezuela and Israel
3. The memory of the day, with its photo (photos are a core part of the gift)
4. Domino puzzle, footer, answer printed upside down

### How the headlines work (`club55/news.py`)

- Source: Google News RSS. Business uses the Business section; Venezuela and
  Israel use a search limited to the last day (`when:1d`). No API key.
- Language follows the memory's ticket language (`es` uses the US Spanish
  edition, `en` the US English one).
- One headline per topic. Google's trailing ` - Source` is stripped and printed
  on its own line as attribution, and a headline that appears under two topics
  is only printed once. Headlines are capped at 150 characters.
- Each day's result is cached in `club55_meta` (`news:<YYYY-MM-DD>:<lang>`), so a
  reprint or retry shows the same stories as the morning ticket.
- Failures never block printing: a topic that fails is skipped, and if all
  three fail the section is omitted.
- To change topics, edit `TOPICS` in `club55/news.py`.

## Planned: calendar sync ("Hoy en tu agenda")

Goal: up to three of Dad's events for the day, between the weather and the
headlines, e.g. `10:00 Dentista · 1:00 p. m. Almuerzo con Carlos`.

**Recommended approach: secret iCal link (no OAuth).**

1. In Google Calendar: Settings → the calendar → *Integrate calendar* → copy the
   **Secret address in iCal format**.
2. Store it on Vercel as `CALENDAR_ICS_URL` (production only). Treat it like a
   password: anyone with the link can read the calendar, and it can be revoked
   by resetting it in the same settings page.
3. Add `club55/calendar.py`: fetch the `.ics`, parse it with the `icalendar` +
   `recurring-ical-events` packages (needed for repeating events), keep today's
   events in `America/New_York`, sort by start time, and take the first three.
   All-day events print first without a time.
4. Cache per day in `club55_meta` like the news, render as an optional section,
   and fail closed (no section) if the fetch fails.

Alternatives considered:

- **Google Calendar API with OAuth (`calendar.readonly`)**: gives access to
  every calendar he has, but needs a Google Cloud project, a consent screen and
  a refresh token that can expire. More moving parts than a gift should have.
- **Apple/iCloud calendar**: iCloud can also publish a calendar as a link, so
  the same `.ics` code works there.

Privacy: event titles print on paper on his desk and are saved in the print job
history. Ask Dad before turning this on, and offer to print only times plus
titles, or only the number of events.

Other ideas noted for later: a "this day in family history" line from dated
memories, upcoming family birthdays, and a domino-puzzle streak.

## Email delivery and the Grand Unveiling (`club55/mailer.py`)

A fallback in case the printer is not there on the day, and a way to send
memories by email alongside it.

- `DELIVERY_MODE`: `printer` (default, unchanged), `email` (no print jobs) or
  `both`.
- The first email ever sent is **La Gran Revelación**: it introduces the gift,
  names everyone who wrote a memory, and reveals the first one. Every later email
  is a daily edition. In `email` mode the unveiling says the printer is on its
  way.
- Each email has the gold crest, the memory on an ivory card with the photo,
  weather, headlines, the mini sudoku, and the thermal ticket as it would print.
  New submissions include a color JPEG. Earlier submissions use their saved
  thermal image. Images are inline attachments.
- The 7:00 a.m. cron sends it in `email` mode. If sending fails, the day is not
  marked as dispatched, so it can be retried from the admin page.
- Admin page, per memory: **Email Preview**, **Test Email** (any address; marks
  nothing as delivered) and **Unveil by Email** / **Email Now** (sends to
  `EMAIL_TO` and marks the memory as delivered).

Environment variables (Vercel, production):

| Variable | Purpose |
| --- | --- |
| `EMAIL_TO` | Recipient(s), comma separated |
| `EMAIL_FROM` | Sender address (defaults to `SMTP_USER`) |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` (or `SMTP_PASS`) | SMTP login. Gmail: `smtp.gmail.com`, `465`, the Gmail address, and an app password |
| `RESEND_API_KEY` | Use Resend instead of SMTP (needs a verified domain to send to others) |
| `RECIPIENT_NAME` | Name in the greeting, default `Daniel` |

The crest image is `club55/assets/email-crest.png`, made by
`scripts/make_email_crest.py`.

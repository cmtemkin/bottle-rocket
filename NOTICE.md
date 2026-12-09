# Attribution

This project talks to the Nanit cloud the same way the Nanit phone app does. Nanit has no
official API; the endpoints, headers and login flow used here come from existing
open-source work, not from this project:

- **aionanit** and **ha-nanit** by wealthystudent, MIT License:
  https://github.com/wealthystudent/ha-nanit (the `packages/aionanit` client and the
  `custom_components/nanit` Home Assistant integration).
  `src/nanit_logger/api.py` and `src/nanit_logger/tokens.py` are adapted from
  `aionanit/rest.py` and `aionanit/auth.py`: login with MFA, token refresh, `GET /babies`
  and `GET /babies/{uid}/calendar`, plus the row parsing rules for care log entries.
- **jrackerby/nanit**, a fork of ha-nanit that adds diary write actions
  (`log_diaper_change`, `log_bottle_feed`, `log_nursing`, `delete_diary_log`). Write support
  here follows that fork's idea of diary writes; the exact entry shapes were confirmed against
  Nanit's own validation messages. The fork was not publicly reachable on GitHub when last
  checked (2026-12-08), so there is no link.

Both upstream projects are MIT licensed; their copyright notice is kept in `LICENSE`.

This is an unofficial personal tool. It is not affiliated with or endorsed by Nanit.

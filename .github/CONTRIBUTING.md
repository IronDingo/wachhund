# Contributing

Bug reports help most when they say which distribution and desktop you use and what `journalctl --user -u wachhund`
said. Please leave out your token, your ntfy topic and pictures of your home.

## The rehearsals

```sh
sh setup.sh files                                       # the model and the Python packages
.venv/bin/python -m unittest discover -s tests          # everything: about a quarter of an hour
.venv/bin/python -m unittest tests.test_laptop tests.test_first_start       # the quick ones: half a minute
uvx ruff@0.17.8 check
```

They need `ffmpeg`, `ps` and `pgrep`, and a normal user (not root). Nothing in them is real: the rooms come from a sample
video, and Telegram, ntfy, Proton, Tailscale, the lock screen and the speaker are stand-ins. `tests/stage.py` sees to
that, so every test file imports it first.

| File | What happens |
|---|---|
| `test_guard.py` | the real program against staged break-ins, crashes, a full disk, a lost connection |
| `test_hours.py` | hours of guarding with a turned clock; what rings on silent; the outbox, the outage alarm and the backup in trouble |
| `test_home.py` | coming and going: when it arms itself, whom it knows, and that nobody else can use that |
| `test_laptop.py` | lock screens, power, sound: what it does where something is missing |
| `test_first_start.py` | `setup.sh` and `wachhund setup`, from a fresh clone to the first alarm |

## Changes

- A change to what rings, or to what switches it off, comes with a rehearsal that fails without it.
- Short code, few helpers, comments that say why. No new dependency without a strong reason.
- Whatever fails must not stop the watch: it is logged, told if it matters, and the loop goes on.

# Wachhund

The laptop guards the flat: webcam, person detection, alarms on Telegram, clips in a second place, and an alarm for
when the laptop itself is gone. Everything runs on this laptop; no camera maker's cloud is involved.

## Every day

In Telegram, in the chat with the bot:

| Order | What it does |
|---|---|
| `/arm` | locks the laptop, gives you 60 seconds to leave, then sends a photo of what it sees |
| `/arm now` | the same without the 60 seconds, for when you are already out |
| `/disarm` | switches off and closes the camera; unlocking the laptop with your password does the same |
| `/photo`, `/clip`, `/live` | a picture, ten seconds of video, the live page |
| `/status`, `/events` | how it is doing, what happened |
| `/mute 30` | no messages for 30 minutes; it keeps recording and tells you afterwards what you missed. Arming ends a mute |
| `/siren`, `/warn`, `/say …` | noise, a spoken warning in German, or your own words from the laptop's speaker |

The same from a terminal: `wachhund status`, `wachhund arm`, `wachhund disarm`, `wachhund photo`, and so on.

**Before you leave:** laptop open and plugged in, lens towards the door, one lamp on, `/arm`, look at the photo.

## What rings and what doesn't

| It sees | Telegram |
|---|---|
| a person | rings at once with a photo; silent photos and 20-second clips follow; whoever stays rings again every five minutes |
| movement in the dark | rings: it can't tell who it is |
| the picture goes black, or a light goes on in the dark | rings |
| someone turns the laptop, so that the camera looks at something else | rings |
| power unplugged, battery low, lid closed, camera without a picture or hanging | rings |
| a dog, a cat, any other movement | one silent photo, at most every ten minutes |
| the laptop is off, stolen or offline while armed, or can't get through to Telegram | the ntfy app rings, usually within 15 minutes, at the latest after 25 |

## Where the pictures go

1. `recordings/<day>/` on this laptop: at most 3 GB and 30 days. `SHA256SUMS` in each folder shows that a file is
   unchanged since it was recorded.
2. Your Telegram chat: photos at once, clips in pieces of 20 seconds (six per event).
3. Proton Drive, folder `Wachhund`, end-to-end encrypted, 30 days: everything belonging to an alarm.

After 30 days a day's folder goes to Proton Drive's trash, where it stays until you empty that.

Set up once: `wachhund proton` signs in to Proton (it opens the browser) and proves the way with a small test file;
`/phone` in Telegram explains the outage alarm (app “ntfy”) and lets you test it. On the iPhone, allow Telegram and ntfy
in every Focus you use: otherwise the alarm stays silent at night.

## Who can see what

- Telegram: only your own account; the bot ignores everyone else.
- The live page: every device signed in to your Tailscale account, and each of them can also disarm. If you lose one,
  remove it at login.tailscale.com.
- Proton Drive: only you; the files are encrypted before they leave the laptop. Telegram's servers can read what the bot
  sends, as with every bot.
- ntfy: the message says neither who nor where, and the channel's name is random.

## Its limits

- It needs light. In the dark it notices movement but can't recognise anyone.
- Turned from one bare wall to another it may not notice: two empty surfaces look alike.
- After a restart of the laptop it is off and says so: starting up takes the disk password anyway.
- The camera's own light is on while it watches. That is wired into the camera.
- No sound is ever recorded: recording a conversation secretly is a crime (§ 201 StGB). Tell visitors about the camera
  and switch it off when someone is there with you; for pictures inside a flat see § 201a StGB.

## How it works

One program, `wachhund.py`, run by systemd (`wachhund.service`). One thread owns every decision; the others only bring
pictures and orders or carry messages and copies away.

| File | Does |
|---|---|
| `camera.py` | takes the webcam's pictures through ffmpeg, keeps the last seconds in memory, writes the clips |
| `motion.py` | notices movement on a small grey copy of the picture |
| `detect.py` | finds people, dogs and cats (D-FINE small, on the processor) |
| `wachhund.py` | off, arming, armed; events, alarms, power, lid, lock, light, tidying up |
| `bot.py` | Telegram; every message is a file until it has arrived, so nothing is lost while offline (in memory when the disk is full) |
| `outage.py` | leaves a warning at ntfy.sh, due in 15 minutes, and pushes it back every 8 while Telegram works |
| `backup.py` | copies alarms to Proton Drive with Proton's own tool |
| `web.py`, `page.html` | the live page: only on your own Tailscale devices, never on the internet |
| `sound.py`, `say.py` | siren and voice |

Settings are in `config.toml`; after a change: `systemctl --user restart wachhund`.
Its diary: `journalctl --user -u wachhund`.
The Telegram token stays in `~/.config/telegram/credentials.env`, outside this folder.

Rehearsals with staged break-ins (`test_guard.py`) and hours of guarding with a turned clock (`test_hours.py`), without
camera and without sending anything (about a quarter of an hour):

```sh
.venv/bin/python -m unittest discover -s tests
```

## Setting it up again

Needs Arch's `ffmpeg`, `v4l-utils`, `tailscale` and `uv`; the voice needs Kokoro in `~/.local/share/kokoro-onnx`.

```sh
uv sync
sh setup.sh        # fetches the model and Proton's tool, checks both, installs service, command and page
```

## Whose work is in it

- D-FINE small (Apache 2.0), the ONNX version from `onnx-community/dfine_s_coco-ONNX` on Hugging Face
- Proton Drive's command-line tool, from proton.me
- `tests/walk.mp4` from Intel's sample videos (CC BY 4.0), `tests/dog.jpg` from the Darknet project

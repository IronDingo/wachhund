<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/hero-dark.svg">
    <img src="docs/hero-light.svg" width="830" alt="An enamel sign with a dachshund that is also a laptop. Wachhund turns a Linux laptop into a burglar alarm. Warnung vor dem Laptop: beware of the laptop.">
  </picture>
</p>

**Wachhund turns a Linux laptop into a burglar alarm.** It watches the room through the webcam, recognises people on the
laptop itself, and makes your phone ring with a photo. [Press a doorbell](https://irondingo.github.io/wachhund/#bells) and see
what would arrive. The name is German for watchdog; say *VAHKH-hoont*.

<p align="center">
  <img src="docs/alarm.gif" width="760" alt="A person walks into the room. The phone rings with a photo of them, and a clip follows three seconds later.">
</p>

<p align="center"><sub>The messages, photos and delays are from a real run of the program against a sample video by Intel.
Over the real internet, handing a photo to Telegram took 1.1 seconds.</sub></p>

<p align="center"><a href="#set-it-up">Set it up</a> · <a href="#every-day">Every day</a> · <a href="#what-rings-and-what-doesnt">What rings</a> ·
<a href="#who-sees-the-pictures">Who sees the pictures</a> · <a href="#compared-with-others">Compared with others</a></p>

## Why a laptop?

You already own one, and it has what a bought camera lacks: a battery, a processor that can tell a person from a cat, a
loudspeaker, and a lock that opens only for you.

- **It barks when it is stolen.** Unplug it, close it, cover it or turn it away, and your phone rings. Carry it off, and your
  phone still rings, usually within 15 minutes: while armed, the laptop keeps pushing back a warning at
  [ntfy.sh](https://ntfy.sh), and once nobody pushes any more, it goes off.
- **It knows you by your password.** Come home, unlock the laptop, and the alarm is off. No app, no second code, no account
  with a camera maker.
- **It tells you what's wrong before you leave.** When you arm it, it sends what it sees, and it rings if the room is too dark,
  the charger is out or the screen isn't locked.

By their own documentation, none of the nine well-known programs and nine small ones looked at for this page does all three. The rest,
recognising people and writing to Telegram, [others can do as well](#compared-with-others).

## Is it for you?

| You need | It can't |
|---|---|
| a laptop with Linux (systemd) and a webcam that gives MJPEG pictures, as most do; plugged in and left open | see in the dark: in dim light it notices movement but recognises nobody, in a nearly black room it notices nothing, so leave a lamp on |
| Telegram on your phone | watch more than one room |
| the free ntfy app, so that it also rings on silent, and when the laptop itself is gone | call the police; it is no certified alarm system |
| no graphics card: guarding a quiet room took about 17 % of one processor core and 240 MB on the laptop it was built on | send anything while the internet is down; it sends it afterwards, and ntfy rings in the meantime |

## Set it up

```sh
git clone https://github.com/IronDingo/wachhund
cd wachhund
sh setup.sh
```

`setup.sh` tells you which packages are missing and how your distribution installs them; it never runs `sudo` itself. Then it
fetches the detection model, installs a user service and walks you through the rest: a Telegram bot of your own, the right
camera, and **a test that makes your phone ring**. Don't skip that one. The very first real alarm went unheard, most likely because
the phone was on Do Not Disturb. Since then there is `/phone`, for a ring that comes through all the same.

| System | How far it is tried |
|---|---|
| Arch with Omarchy | built there, and it guards a real home |
| Ubuntu 24.04, Fedora 45 | installed in a container, all tests passed |
| Debian 13, Arch | installed in a container, the shorter tests passed |
| GNOME and KDE Plasma | locking and unlocking are built in, but were only tried with a stand-in for the desktop |
| other desktops, ARM laptops | not tried; where it can't see the lock screen, it says so and you switch it off with `/disarm` |

If you try one of the last two rows, please say in an issue how it went.

Optional, each of them once:

| For | Do this |
|---|---|
| **a ring that is hard to miss**: on silent, in Do Not Disturb, and when the laptop itself is gone | send `/phone` to your bot and follow it (two minutes, free app “ntfy”; an iPhone needs its version 1.9) |
| the live picture on your phone | install [Tailscale](https://tailscale.com) on the laptop and the phone, then run `sh setup.sh` again |
| arming by itself when you leave, and no ring when you come home | with Tailscale on both, send `/auto` to your bot and [read on here](#by-itself) |
| an encrypted second copy of every alarm | `wachhund proton` (Proton Drive; 64-bit Intel and AMD) |
| a voice for `/say` and `/warn` | install `espeak-ng` |
| a face for your bot | `wachhund dress` |

## Every day

**Going out:** laptop open and plugged in, facing the door, a lamp on. Send `/arm` to your bot. The laptop locks itself, you have 60
seconds to leave, and then the photo arrives. Look at it: is the door in it? If no photo comes, nobody would hear an
alarm either.

**Coming home:** unlock the laptop. Good laptop.

| Order | What it does |
|---|---|
| `/arm`, `/arm now` | switch on, with or without the 60 seconds |
| `/disarm` | switch off and close the camera |
| `/auto`, `/auto off` | arm itself when you leave, and know you when you come home |
| `/photo`, `/clip`, `/live` | a picture, ten seconds of video, the live page |
| `/status`, `/events` | how it is doing, what happened |
| `/mute 30` | no messages for 30 minutes; it keeps recording and tells you afterwards what you missed |
| `/siren`, `/warn`, `/say` | noise, a spoken warning (in German), or your own words from the laptop's speaker |
| `/ring` | a test: does your phone ring? |

The same works in a terminal: `wachhund arm`, `wachhund status`, and so on. So it also works on a key; in Hyprland for example with
`bind = SUPER SHIFT, L, exec, wachhund arm`. On Omarchy 4 the line goes into `~/.config/hypr/bindings.lua` and reads
`o.bind("SUPER + SHIFT + L", "Arm Wachhund", "wachhund arm")` (taken from Omarchy's source, not tried yet).

### By itself

After `/phone` and `/auto` you need no order any more. The laptop asks your phone through your own Tailscale network where it is. Without
`/phone` it arms itself all the same, but then it rings as soon as you come in instead of waiting for you: if somebody broke the laptop
meanwhile, only the ntfy app could still ring.

- **You leave:** your phone has been out for five minutes, and the laptop is locked. It arms itself and sends you the photo, silently. The
  button under it switches it off again, for example when somebody is still at home. Between midnight and five it only asks, because a
  phone may drop the Wi-Fi while you sleep.
- **You come home:** the photo of you comes at once, but silently. As soon as your phone is found in the home network, it switches itself
  off and tells you, with a ring and that photo. Unlocking the laptop does the same.
- **Somebody else comes in:** the photo comes silently as well, and 30 seconds later it rings (`wait_seconds` in `config.toml`; with 0 it
  rings at once, and the phone switches nothing off). Then only you can switch it off, no longer your phone by itself.

Take the phone with you, with Wi-Fi on. One that stays at home switches nothing off. If yours doesn't answer, or you come back within five
minutes, unlock the laptop. What could fool it is on the [security page](.github/SECURITY.md).

**With one tap,** if you prefer that: in the iPhone's app Shortcuts, make a shortcut with the action “Get Contents of URL”: the address of
your live page with `arm` behind it, method POST, and a header `X-Wachhund` with the value `1`. It can sit on the lock screen, the Action
button or an NFC tag at the door. With `coming` instead of `arm`, in an automation for when you arrive, your phone announces you itself; that
helps if it is slow to join the Wi-Fi. Don't make one with `disarm`: if the phone stays at home, a burglar could start it. (The rehearsals send
the same request; on a real iPhone it is not tried yet.)

## What rings and what doesn't

| It sees | Your phone |
|---|---|
| a person | rings at once with a photo; silent photos and 20-second clips follow; whoever stays rings again every five minutes |
| movement in the dark, if the camera can still make it out | rings: it can't tell who it is; then, for almost five minutes, whoever comes in is only a silent photo (with a lamp on: one minute) |
| fireworks, lightning or headlights that flash into the dark room | single flashes: usually silent; if it all starts at once, out of a quiet night, it rings after about six seconds with nobody there (both tried with simulated fireworks only); light that stays there rings after four seconds |
| the picture goes black, or a light goes on in the dark | rings |
| someone turns the laptop, so that the camera looks at something else | rings |
| power unplugged, battery low, lid closed, camera without a picture or hanging | rings |
| a dog, a cat, any other movement | one silent photo, at most every ten minutes |
| the laptop is off, stolen or offline while armed, or can't get through to Telegram | the ntfy app rings, once, usually within 15 minutes, at the latest after 25 |

[Press the bells](https://irondingo.github.io/wachhund/#bells) on the website, and you see what arrives on the phone.

With the ntfy app set up, whatever rings also rings on silent and in Do Not Disturb, again and again for ten minutes, until
you press a button, send an order, open the live page or unlock the laptop. These rings lie ready at ntfy.sh, so smashing the
laptop doesn't end them. Only the warning that the laptop itself is gone is a single message, so it sounds once. A note about the program itself,
such as a full disk, rings in Telegram only.

It can also bark by itself: set `bark_after_seconds` in `config.toml`, and when somebody is there and you don't react, the
laptop warns them aloud, and then its siren goes off. That is off by default, because of the neighbours.

With `/auto` and `/phone`, a person, movement in the dark and a light wait 30 seconds for a sign that it's you; the silent photo comes at
once. Whatever is done to the laptop itself still rings at once.

After a restart, it depends on the disk: if starting the laptop takes the password of an encrypted disk, it takes you for the owner, tells you
and switches itself off. Otherwise it stays armed.

Doesn't bite. Sends photos.

## Who sees the pictures

- **On the laptop:** at most 3 GB and 30 days, in `recordings/`. After `/auto`, its log also shows when your phone left and came back.
- **Telegram:** only your account; the bot ignores everybody else. Telegram's servers can read what a bot sends, as with every bot.
- **The live page:** only devices signed in to your own Tailscale account, and each of them can also switch the alarm off. If you lose
  one, remove it there. Nothing is open to the internet.
- **Proton Drive**, if you want it: encrypted before it leaves the laptop, kept for 30 days.
- **ntfy.sh:** learns in a few words what rings and when, like “Person, 20:57:03”, or that a warning is due. Never a picture, and no
  name; the channel's is random. But its logs keep your internet address and the time of every request for up to 60 days ([its privacy
  page](https://docs.ntfy.sh/privacy/)), and as the laptop writes every eight minutes, they show when it was on guard.
- **Microsoft:** nothing. The detection library would report usage data there by default; Wachhund switches that off.
- **Sound is never recorded.** In Germany, secretly recording a conversation is a crime (§ 201 StGB), and pictures from inside a home are
  protected as well (§ 201a StGB). Tell visitors about the camera, switch it off when somebody is with you, and look up the law where
  you live.

## Compared with others

From their own documentation, read on 27 December 2026; none of them was installed for this. “Not found” means that it isn't written there,
not that it doesn't exist. When a laptop is a good camera at all, and when to buy one instead:
[Can you use an old laptop as a security camera?](https://irondingo.github.io/wachhund/old-laptop-security-camera.html)

| | Recognises people without a graphics card | Rings when the guarding device itself is gone | Switches off when you come home | Take it instead for |
|---|---|---|---|---|
| **Wachhund** | yes | yes | by unlocking the laptop, or by your phone | |
| [Frigate](https://docs.frigate.video/) | [yes](https://docs.frigate.video/configuration/object_detectors/) | with a [second machine](https://docs.frigate.video/integrations/mqtt/) or [an add-on](https://frigate-notify.0x2142.com/latest/config/file/) | [by hand](https://docs.frigate.video/configuration/profiles/) | several cameras, recording round the clock, Home Assistant |
| [ZoneMinder](https://github.com/ZoneMinder/zoneminder) | with [an add-on](https://zmeventnotificationng.readthedocs.io/en/latest/guides/hooks.html) | not found | [by hand](https://zoneminder.readthedocs.io/en/latest/userguide/gettingstarted.html) | many cameras and long archives |
| [Agent DVR](https://www.ispyconnect.com/) (closed source) | yes; the built-in recognition [needs a licence](https://www.ispyconnect.com/docs/agent/ai-config) | [yes](https://www.ispyconnect.com/docs/agent/server-settings) | [by hand or schedule](https://www.ispyconnect.com/docs/agent/profiles) | Windows, macOS, and knowing *who* it is |
| [motionEye](https://github.com/motioneye-project/motioneye) | not found | not found | [by hand or schedule](https://github.com/motioneye-project/motioneye/wiki/Set-up-a-working-schedule) | several simple cameras on a small computer |
| [Haven](https://github.com/guardianproject/haven) | no | in part: [a sign of life](https://github.com/guardianproject/haven/blob/master/src/main/res/values/strings.xml) whose absence you must notice | with a code on the phone | a spare Android phone instead of a laptop (last release 2021) |
| [WhoSatHere](https://github.com/angochieuq/whosathere) | faces, not people | not found | by unlocking and showing your face | Windows, and somebody at your computer rather than in your home |
| [hippo_sentry](https://github.com/maiminh1996/hippo_sentry) | yes | not found | by hand | a similar idea in Docker |

## How it is tested

An alarm that fails silently is worse than none, so most of the work went into the ways it could stay silent.

- **Staged break-ins:** the complete program runs against a sample video and a stand-in for Telegram: somebody walks in, a dog, a coat on
  a hook, darkness, a crash in the middle, a full disk, no internet.
- **Hours in seconds:** further tests turn the clock through long nights of guarding.
- **New Year's Eve:** simulated fireworks flash into a dark room, and over a coat that looks like a person: silence. Then somebody walks
  through the dark room between two flashes, and it rings. Flashes without a pause, out of a quiet night, ring as well, with
  nobody there. That was tried separately and isn't among these tests yet.
- **Old bugs put back:** 27 of them went back into the code, one at a time. The tests caught every one.
- **Endurance:** 13 staged break-ins within 11 minutes, 13 alarms, 52 clips sent, memory level.
- **A theft:** the program was cut off in mid-run, as if somebody had taken the laptop. The warning came after 12.8 minutes.
- **The ring on silent, at the real ntfy.sh:** the first one was accepted after 0.4 seconds, eight more lay ready. After a press of the button
  all of them were taken back within 5 seconds, and none came later.
- **Not yet:** that ring on a real phone (`/phone` ends with a test on yours), `/auto` in daily life, and real fireworks.

You can run all of it yourself, without a camera and without sending anything (a bit over twenty minutes):
`.venv/bin/python -m unittest discover -s tests`

## How it works

One program, run by systemd. One thread owns every decision; the others only bring pictures and orders, or carry messages and copies
away. Every message is a file until Telegram has it, so neither a crash nor a lost connection swallows an alarm.

| In `src/` | Does |
|---|---|
| `camera.py`, `motion.py`, `detect.py` | take the pictures, notice movement, recognise people, dogs and cats |
| `wachhund.py` | off, arming, armed; events, alarms, power, lid, lock and light |
| `home.py` | has he left, has he come home? |
| `bot.py`, `loud.py`, `outage.py` | Telegram, the ring on silent, and the warning for when the laptop is gone |
| `backup.py` | the copies on Proton Drive |
| `web.py`, `page.html` | the live page |
| `sound.py`, `say.py` | siren and voice |
| `firststart.py` | the guided set-up |

Settings are in `config.toml`; after a change, run `systemctl --user restart wachhund`. Its diary: `journalctl --user -u wachhund`.

## Whose work is in it

- [D-FINE](https://github.com/Peterande/D-FINE) small, the detection model (Apache 2.0), as an
  [ONNX file](https://huggingface.co/onnx-community/dfine_s_coco-ONNX) that `setup.sh` downloads
- the person in the film, in the tests and on the website: [Intel's sample videos](https://github.com/intel-iot-devkit/sample-videos)
  ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)), cut and shortened
- the dachshund in the tests and on the website: [a photo by Albert Jankowski](https://commons.wikimedia.org/wiki/File:Animals_002.jpg) (public domain)
- the optional backup: Proton Drive's own command-line tool, downloaded from proton.me when you set it up
- “Warnung vor dem Laptop” and the website are set in [DINish](https://github.com/playbeing/dinish) (SIL Open Font License 1.1)
- written together with Claude Code

Wachhund itself is under the [MIT licence](LICENSE). Found a way past the dog? Please
[tell me privately](.github/SECURITY.md).

# Security

## What Wachhund protects against

- **Somebody walks in while you are out.** A photo leaves the laptop at once, so taking the laptop doesn't take the
  picture back. The next rings lie ready at ntfy.sh, so smashing it doesn't end them either.
- **Somebody takes the laptop, or its power or internet.** Unplugging it, closing the lid, covering or turning the
  camera rings at once. If the laptop falls silent while armed, a warning at ntfy.sh rings your phone, usually within
  15 minutes, at the latest after 25.
- **Somebody else gives it orders.** The bot obeys one Telegram chat and answers nobody else. The live page listens on
  the laptop only and answers only what comes through your own Tailscale network as you.
- **Somebody tricks it into switching off.** Unlocking disarms only if the very lock screen that was seen closed is
  opened. After a crash of the desktop, a restart of the login service, or a restart of a laptop whose disk is not
  encrypted, it stays armed. After `/auto`, your phone does it as well, but only if it left when you did (at the latest
  ten minutes after the laptop was armed), has been back in the same network for less than ten minutes, and nothing has
  rung since. It has to answer with its Tailscale key, so a copy of its name or its Wi-Fi address is of no use.

## What it doesn't protect against

- It is no certified alarm system, it calls no police, and it sees one room. It needs light: in dim light it notices
  movement but recognises nobody, and in a nearly black room it notices nothing.
- In a dark room it goes by what gets darker, because whoever is there stands before something. Light alone rings only
  if it stays for four seconds, or flickers for six in a night without other flashes. So fireworks that start all at
  once ring with nobody there, and the beam of a torch may pass for headlights until its owner is in the picture. Leave
  a lamp on: then it recognises people.
- After it has rung for movement in the dark, it doesn't ring for the next one for almost five minutes. Whoever comes in
  then, even after a false ring, is only a silent photo. With `/phone` the first ring repeats until you react, but no
  new one starts. With a lamp on it is one minute, so leave a lamp on.
- While light flashes into a lit room, whatever looks as it did in the calm room counts as a thing, like a coat on a
  hook. So somebody who was in the picture already when you armed it doesn't ring then until they take a step.
- Whoever knows the password of your laptop, or has your unlocked phone, can switch it off. So can anybody where the
  lock screen asks for no password.
- After `/auto`, the phone in your pocket is a key: whoever steals it, unlocked or not, can come in without a ring. You
  still get the photo, and the message that it has switched itself off rings. If you lose the phone, remove it from your
  Tailscale network.
- After `/auto` and `/phone`, a burglar has 30 seconds before it rings. If the laptop falls silent within them, ntfy.sh
  rings after a minute. Without its app nothing could, so until `/phone` is set up no ring waits. If you don't want to
  wait at all, set `wait_seconds = 0`: then it still arms itself, but the phone switches nothing off.
- `/auto` knows that the phone is in your network, not that it is in your flat. If you come back but stay at a
  neighbour's, whoever walks in within ten minutes is taken for you. And somebody who is already in your network and
  knows how could pass the laptop's questions on to your phone far away, so that it seems to be back.
- If you forget your phone at home, no alarm can reach you. After `/auto` there is one more catch: some phones lose the
  Wi-Fi in their sleep, and that looks like leaving. Ten minutes after the laptop was armed it no longer counts. But if
  it happened before, and the phone finds the Wi-Fi again when somebody comes in, it looks as if you came home.
- If a disk is encrypted but opens by itself (with the laptop's TPM chip) and Wachhund doesn't notice that, a restart
  switches it off. Set `unlock_disarms = false` in `config.toml` if yours does.
- Telegram's servers can read what the bot sends. ntfy.sh learns in a few words what rings and when (“Person,
  20:57:03”), but no name, and it never gets a picture. Its logs keep your internet address and the time of every
  request for up to 60 days. The laptop writes every eight minutes, so they show when it was on guard. Apple or Google
  pass these messages on to your phone.
- Whoever knows the name of your ntfy channel can read those words, make your phone ring and end the ringing. The
  alarm itself they can't switch off. The name is random and lies in `state/ntfy-topic`.
- ntfy.sh takes 250 messages a day from one internet address. Behind a VPN you share that with strangers. If nothing is
  left, only Telegram rings, and it tells you that ntfy.sh doesn't answer.
- Whoever reads the token in `~/.config/wachhund/telegram.env` can write as your bot and take its orders away. Only
  your own account can read that file; programs that run as you can, too.
- While nobody is logged in (after a restart, or a crash of the desktop) it can open the camera only if your user is in
  the group `video`. `setup.sh` tells you if not.
- The recordings lie on the laptop as ordinary files. Encrypt its disk.

## Reporting a weakness

Please don't open a public issue. On this repository's page choose **Security**, then **Report a vulnerability**: only
the maintainer sees it. Leave out your token, your ntfy topic and pictures of your home. Fixes go into the newest
version only.

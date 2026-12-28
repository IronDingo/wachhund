# Security

## What Wachhund protects against

- **Somebody walks in while you are out.** A photo leaves the laptop at once, so taking the laptop doesn't take the
  picture back.
- **Somebody takes the laptop, or its power or internet.** Unplugging it, closing the lid, covering or turning the
  camera rings at once. If the laptop falls silent while armed, a warning at ntfy.sh rings your phone, usually within
  15 minutes, at the latest after 25.
- **Somebody else gives it orders.** The bot obeys one Telegram chat and answers nobody else. The live page listens on
  the laptop only and answers only what comes through your own Tailscale network as you.
- **Somebody tricks it into switching off.** Unlocking disarms only if the very lock screen that was seen closed is
  opened. After a crash of the desktop, a restart of the login service, or a restart of a laptop whose disk is not
  encrypted, it stays armed.

## What it doesn't protect against

- It is no certified alarm system, it calls no police, and it sees one room. It needs light: in dim light it notices
  movement but recognises nobody, and in a nearly black room it notices nothing.
- Whoever knows the password of your laptop, or has your unlocked phone, can switch it off. So can anybody where the
  lock screen asks for no password.
- If a disk is encrypted but opens by itself (with the laptop's TPM chip) and Wachhund doesn't notice that, a restart
  switches it off. Set `unlock_disarms = false` in `config.toml` if yours does.
- Telegram's servers can read what the bot sends. ntfy.sh learns that an alarm is due, but not whose or where.
- Whoever reads the token in `~/.config/wachhund/telegram.env` can write as your bot and take its orders away. Only
  your own account can read that file; programs that run as you can, too.
- While nobody is logged in (after a restart, or a crash of the desktop) it can open the camera only if your user is in
  the group `video`. `setup.sh` tells you if not.
- The recordings lie on the laptop as ordinary files. Encrypt its disk.

## Reporting a weakness

Please don't open a public issue. On this repository's page choose **Security**, then **Report a vulnerability**: only
the maintainer sees it. Leave out your token, your ntfy topic and pictures of your home. Fixes go into the newest
version only.

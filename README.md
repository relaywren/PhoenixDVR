# Phoenix DVR

> **Please read first.** Phoenix builds on several existing open-source projects, but
> the rest of it was written by AI. It has been tested on only a few boxes, and we do
> not yet know every device it will run on. It may not work on yours, and the install
> could leave your box unusable. Proceed at your own risk.

Phoenix turns a set-top box with a built-in hard drive back into a working TV
recorder. Plug in an antenna, and you get live TV you can pause, a programme guide,
and recordings you can watch, skip through and pick up where you left off. Everything
runs on the box in your living room, and it can work entirely offline if you like.

You use it from the TV with the box's own remote, or from any phone, tablet or
computer on your home network through Phoenix's web page.

![The Phoenix main menu on the TV](docs/images/main-menu.png)

*Channel names, programmes and recordings in these screenshots are made-up sample data.*

## On the TV

| Programme guide | Recordings |
|---|---|
| ![The grid programme guide on the TV](docs/images/tv-guide.png) | ![The recordings list on the TV](docs/images/tv-recordings.png) |

**Watch live TV, and pause it.** Live TV keeps a rolling buffer on the hard drive
(four hours by default, adjustable in Settings). You can pause, rewind and
fast-forward within it, and catch back up to live whenever you like. One of the
box's four tuners is set aside just for live TV, so watching never gets in the way
of a recording.

**Record programmes and series.** Pick a show in the guide and choose to record it
once or record the whole series. Up to three channels can record at once, using the
box's other three tuners. Shows that are still recording appear at the top of the
Recordings list marked *RECORDING NOW*, and you can start watching them before they
finish.

**Play back with proper controls.** Recordings support fast-forward and rewind at
several speeds, skipping, pausing and scrubbing along a progress bar. If you stop
part-way through, Phoenix remembers the spot and offers *Resume* or *Start from
beginning* next time.

**Browse the guide.** The programme guide is a grid of channels against time, two
hours at a glance, and it scrolls about a week ahead. Guide information normally
comes from the over-the-air TV signal itself. You can also add to it or replace it
with an XMLTV feed in Settings.

**Find channels automatically.** On first start, Phoenix searches the airwaves for the
channels in your area.

## Themes

Phoenix's menu comes in four looks. Choose one on the TV in **Settings > Themes**, or
from the web page.

![The programme guide in each of the four themes](docs/images/themes-guide.png)

- **Molten** (the default): Phoenix's own design, a phoenix emblem with ember red
  flowing into gold, on warm black.
- **Sapphire**: Molten in blue, on cool greys.
- **High Contrast**: white on black and dark greys, with a white selection bar, for
  easier reading.
- **MythCenter**: the blue backdrop, green glass selection and page pictures of
  MythTV's MythCenter-wide theme.

![The home menu in each of the four themes](docs/images/themes-home.png)

You can also make your own. A theme is a small `.zip` holding a `theme.json` with its
colours, plus optional pictures, fonts and extra CSS. Upload it from the web page's
Settings tab. The guide for theme makers is in [dvr/docs/THEMES.md](dvr/docs/THEMES.md),
with a starter theme in `dvr/docs/themes/example/`.

![The MythCenter theme's Settings page, with a picture for each item](docs/images/mythcenter-settings.png)

*The MythCenter theme uses pictures from the MythCenter-wide theme for MythTV, adapted
from 'MythCenter' by Jeroen Brosens.*

## On your phone, tablet or computer

Phoenix has its own web page. Type the box's IP address, shown on the TV in
**Settings > Device info**, into any browser on your home network. The first time, the TV shows a six-digit code: type it in
to pair that device. 

![The web remote, On now and Recordings pages on a phone](docs/images/web-phone.png)

- **Remote**: Control the DVR directly, including power, channel up and
  down, pause, record and subtitles.
- **On now**: what is showing on every channel, how far through it is, and what is on
  next. Start any channel on the TV with one tap.
- **Guide**: the full guide as a grid, or one channel at a time with search. Tap a programme to watch it (either on the TV or your device), record it or record the series.
- **Recordings**: your recordings, scheduled recordings and series. Play a recording on
  the TV (or your device), download it, delete it, or cancel what is scheduled.
- **Settings**: Review the hard drive's free space, what each tuner is doing, along with its signal
  strength and quality, the theme for the TV, and your paired devices.

![The web guide on a computer](docs/images/web-guide.png)

| A programme in the guide | Recordings |
|---|---|
| ![A programme's details with Watch on TV, Watch in VLC and Record buttons](docs/images/web-programme.png) | ![The web recordings page with a recording opened](docs/images/web-recordings.png) |

**Watch on the device itself.** The web interface does not have a built in player, so it will hand-off to an app. **Watch in VLC** opens a live channel or a recording
in [VLC](https://www.videolan.org/vlc/) on Android, iPhone, iPad or a computer, and the
Settings tab offers a playlist of every channel. For a full app with the guide and
recordings, use [TVHClient](http://tvhclient.com/) on a phone or tablet, or
[tvhplayer](https://github.com/mfat/tvhplayer) on a computer. Each show you watch on
another device uses one of the box's tuners.

| Tuners and watching apps | TV themes |
|---|---|
| ![Settings: hard drive, tuner signal and the apps for watching](docs/images/web-settings.png) | ![Settings: choosing or uploading a TV theme](docs/images/web-themes.png) |

## How it works

Phoenix is built around the open-source [Broadcom stblinux](https://github.com/Broadcom/stblinux)
and [Tvheadend](https://tvheadend.org/) projects:

- **The tuner manager** (part of Phoenix) controls the box's four TV tuners. It
  searches for channels, then hands three of the tuners to Tvheadend and keeps the
  fourth for live TV. It also reports each tuner's signal strength and quality.
- **Tvheadend** does the "TV server" work behind the scenes: it keeps the channel list,
  gathers the programme guide, and runs scheduled recordings, saving them to the hard
  drive. It is also what lets apps on other devices watch the box.
- **The Phoenix menu and player** are what you see on the TV. The menu asks Tvheadend
  for channels, guide listings and recordings, and the player shows them on screen.
- **The Phoenix web page** runs on the box (port 80) and uses the same menu, so a tap on
  your phone does the same as a press on the remote.

Your settings, recordings and guide choices live on the box's hard drive, separate from
the Phoenix software, so updating Phoenix leaves them in place. If you prefer, you can
ignore the Phoenix menu entirely and use Tvheadend's own web interface (port 9981) to
manage, stream and schedule shows.

If you want to go back to what the box had before, remove the Phoenix USB stick and it
will restart as its old self.

## Setting up a box

Boxes are set up from a Windows PC with **PhoenixSetup**, the Windows installer. You'll
need a spare USB stick, which stays plugged into the box, an Ethernet cable and the
box's remote.

![The PhoenixSetup start screen](docs/images/installer-home.png)

Existing Phoenix boxes can be updated either on the DVR itself or via the same installer program: choose **Update my DVR**.
Your recordings and settings are kept.

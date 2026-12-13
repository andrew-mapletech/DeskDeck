<p align="center">
  <img src="docs/hero.png" alt="DeskDeck running on an iPad, showing Mac stats, Claude Code sessions and live activity" width="100%">
</p>

<p align="center">
  <b>A live desk dashboard and shortcut deck for your Mac, on a spare iPad.</b><br>
  Nothing to install on the iPad. Only Python's standard library on the Mac.
</p>

<p align="center">
  <img alt="macOS" src="https://img.shields.io/badge/macOS-000?logo=apple&logoColor=white">
  <img alt="Python 3.9+" src="https://img.shields.io/badge/python-3.9%2B-00e5ff?logo=python&logoColor=white&labelColor=05080b">
  <img alt="No dependencies" src="https://img.shields.io/badge/dependencies-none-1fff9c?labelColor=05080b">
  <img alt="iPad web app" src="https://img.shields.io/badge/iPad-home%20screen%20web%20app-7c6cff?labelColor=05080b">
</p>

---

## Features

| | |
|---|---|
| 🏠 **Dashboard** | The page DeskDeck opens on: a clock with this month's calendar, the weather with the next hours, your reminders and events for today, and four buttons of your own. Calendar and reminders update within seconds of a change. |
| 📊 **Mac stats** | CPU, memory, disk and network with live sparklines. Sampled only while the iPad is looking. |
| ✳️ **Claude Code** | A plan-limit meter (% of your 5-hour and weekly limits); token usage for the 5-hour window, the week and today; every open session and what it's doing; a live feed of tool calls. |
| 🔔 **"Needs you" alerts** | A banner and a chime when a Claude Code session is waiting for your permission or answer. |
| 🎛️ **Shortcut deck** | Buttons that open apps, links, keystrokes, Apple Shortcuts, shell commands, or lock the Mac. Press an app button again to hide the app. |
| 🎧 **Now Playing** | Spotify, Music, and YouTube / SoundCloud / Spotify Web in Brave, Chrome, Edge, Arc or Safari. Play/pause, skip and volume. |
| 😴 **Never wakes the Mac** | While the Mac sleeps, DeskDeck shows **Mac asleep** and won't send it anything that would wake it. |
| 🔁 **Runs 24/7** | A background service that starts at login and restarts itself if it stops. |

<p align="center">
  <img src="docs/shortcuts.png" alt="Shortcuts page: a 4×4 grid of colored buttons and a Now Playing panel" width="100%">
</p>

<p align="center">
  <img src="docs/alert.png" alt="Alert banner: billing — Claude needs your permission to use Bash" width="100%">
  <br><sub>When a Claude Code session needs you, a banner appears on every page and the iPad chimes.</sub>
</p>

## What's new

- **New Dashboard.** DeskDeck now opens on a Dashboard with three columns: a clock with this month's calendar, the weather from [Open-Meteo](https://open-meteo.com) with the next 12 hours, and today's reminders and events. Four buttons of your own sit below. The Mac stats and Claude Code moved to the **System** page, the last tab. See [Dashboard](#dashboard).
- **Live calendar and reminders.** Changes on the Mac, or synced to it from your other devices, show up within seconds. Weather is refreshed every 5 minutes.
- **DeskDeck never wakes a sleeping Mac.** See [Shortcut buttons](#shortcut-buttons).
- **The screen stays on, and the iPad can still lock.** DeskDeck now also runs over `https` with its own certificate, so Safari lets it keep the screen awake. Auto-Lock can stay short: when you lock the iPad, the screen turns off as usual. The installer's link opens a setup page that installs the certificate in four taps.
- **New button type.** `ipad` opens a link on the iPad itself, for example an iPad shortcut that sets an alarm.

## Quick start

```bash
git clone https://github.com/andrew-mapletech/DeskDeck.git deskdeck
cd deskdeck
python3 install.py
```

The installer:

- checks your Mac and Python (3.9 or newer, from [python.org](https://www.python.org/downloads/) if you don't have one)
- sets up the background service for this Mac and this folder
- offers to add the Claude Code hooks for live session status
- warns about shortcut buttons whose apps aren't installed
- prints the one-time permission steps and **the link to open on the iPad**

On the iPad, open that link in Safari. It's a setup page that installs DeskDeck's own certificate in four taps and then gives you DeskDeck's secure (`https`) link. Open that and tap **Share → Add to Home Screen**. Set **Settings → Display & Brightness → Auto-Lock** to a short time such as **1 Minute**, then tap the screen once so it can play the alert chime. While DeskDeck is open it keeps the screen on by itself, and when you lock the iPad the screen turns off after that minute.

> [!NOTE]
> Safari only lets a page keep the screen on when it's served over `https`, which is why DeskDeck makes a certificate. It's created on your Mac in `.tls/`, only vouches for DeskDeck on that Mac, and its private key never leaves it. DeskDeck answers on two ports: `8770` (plain `http`, for the setup page and the Claude Code hooks) and `8771` (`https`, for the iPad).

> [!TIP]
> Moving to a new Mac or a new folder? Copy the folder, including the hidden `.token` file and `.tls` folder so the iPad link and certificate keep working, and run `python3 install.py` again.

| Command | What it does |
|---|---|
| `python3 install.py` | Install, or repair after a move |
| `python3 install.py --check` | Report what's set up and change nothing |
| `python3 install.py --uninstall` | Remove the background service (asks about the hooks) |

## Shortcut buttons

Edit [`shortcuts.json`](shortcuts.json). The iPad picks up changes within 2 seconds, with no restart. Each button has an `id`, a `label`, an emoji `icon`, an optional border `color`, and a `type`:

| type | field | example |
|---|---|---|
| `app` | `app` | `"Visual Studio Code"`. Press again while it's in front to hide it. |
| `url` | `url` (+ optional `app`) | `"https://github.com"`. Add `"app": "Brave Browser"` to open it in Brave. |
| `keys` | `keys` | `"cmd+shift+4"`, `"ctrl+left"`, `"esc"`, `"f5"` |
| `text` | `text` | Types the text into the front app. |
| `shortcut` | `shortcut` | The name of an Apple Shortcuts shortcut. |
| `shell` | `command` | Any command, run on the Mac. |
| `ipad` | `url` | Opens the link on the iPad, not the Mac. `"shortcuts://run-shortcut?name=Lock%20iPad"` runs the iPad shortcut **Lock iPad** (make it in the Shortcuts app with the **Lock Screen** action). |
| `lock` | | Locks the Mac like <kbd>⌃</kbd><kbd>⌘</kbd><kbd>Q</kbd>. The display stays on. |
| `empty` | | A placeholder slot. |

DeskDeck never wakes a sleeping Mac. While the Mac's displays are asleep, the iPad shows **Mac asleep**, dims the Mac's buttons and the media controls, refuses them, and checks in only every 15 seconds. Add `"while_asleep": true` to a button that is safe to run anyway, such as **Sleep Mac** or a command that only talks to another device.

```json
{ "id": "vscode", "label": "VS Code", "icon": "🧩", "type": "app", "app": "Visual Studio Code", "color": "#007acc" }
```

**Logos.** Buttons show the real logo instead of the emoji when there is one: an `app` button shows that app's icon from the Mac, a `url` button shows the site's icon (or the icon of the `app` it opens in), and a `shell` button that runs `open ~/Some/Folder` or `open -a "Some App"` shows that folder's or app's icon. Other buttons, like Lock, keep their emoji. To choose the logo yourself, add `"logo"` with an app name (`"Safari"`), a path to an app, folder or image (`"~/Pictures/me.png"`), or an image URL; `"logo": "none"` keeps the emoji. Logos are cached in `.icons/`; delete that folder to pick up a changed app icon.

`_examples` in the same file holds ready-made buttons (Screenshot, Spotlight, Mission Control, switch desktops…) to copy into `buttons`.

## Dashboard

The first page, and the one DeskDeck opens on. Three columns: the clock with this month's calendar (days with events get dots in their calendars' colors; tap a day to list it), the weather, and **Today** (reminders due today or overdue, plus today's events). Four buttons sit below. Set it up in the `bed` block of `shortcuts.json`:

```json
"bed": {
  "units": "celsius",
  "buttons": ["lock", "sleep", {"id": "bed-3", "type": "empty"}, {"id": "bed-4", "type": "empty"}]
}
```

| key | what it does |
|---|---|
| `units` | `celsius` or `fahrenheit`. |
| `city`, or `lat` and `lon` | Where the weather is for. Leave them out to use the Mac's location, found from its internet address. Weather comes from [Open-Meteo](https://open-meteo.com) and needs no account. |
| `buttons` | Four buttons. Each is the `id` of a button from `buttons` (`"lock"`), a full button written the same way, or `{"id": "bed-1", "type": "empty"}` for an empty slot. |

The calendar and reminders come from the Mac (everything Calendar and Reminders show). They update within seconds of a change, and are read again every minute in any case.

## One-time permissions

macOS asks the first time DeskDeck does each thing. The installer prints this list for your Mac.

| For | Turn on |
|---|---|
| Now Playing in **Brave / Chrome / Edge / Arc** | In the browser: **View → Developer → Allow JavaScript from Apple Events** |
| Now Playing in **Safari** | **Settings → Advanced → Show features for web developers**, then **Develop → Allow JavaScript from Apple Events** |
| Controlling Spotify, Music and browsers | Click **Allow** when asked. You can change it later in **System Settings → Privacy & Security → Automation → Python**. |
| The Dashboard's calendar and reminders | Click **Allow** when asked. Calendars need **Full Access** (**System Settings → Privacy & Security → Calendars**); reminders are read through the Reminders app (**Automation → Python → Reminders**). |
| `keys` and `text` buttons | **System Settings → Privacy & Security → Accessibility → Python** |
| The iPad reaching the Mac | Click **Allow** if macOS asks whether Python may accept incoming connections. |

Without the browser setting, Now Playing still shows a YouTube tab's title, but it can't tell whether it's playing and the buttons can't control it.

## Claude Code integration

`install.py` adds the hooks for you, or you can run `python3 install_hooks.py` directly (`--remove` to undo). The hooks go in `~/.claude/settings.json`, a backup is saved first, and each event is sent only to DeskDeck on `127.0.0.1`. If DeskDeck isn't running, a hook gives up after 1 second. Restart any open Claude Code sessions afterwards.

Token counts come from Claude Code's local logs in `~/.claude/projects`. The percentage of your plan used comes from Claude Code's own cache, so run `/usage` in Claude Code to refresh it.

## The background service

DeskDeck runs as `~/Library/LaunchAgents/com.deskdeck.server.plist`. It starts at login and restarts within about 10 seconds if it stops. The log, including the iPad link, is at `~/Library/Logs/DeskDeck.log`.

```bash
launchctl kickstart -k gui/$(id -u)/com.deskdeck.server   # restart after editing server.py
launchctl bootout gui/$(id -u)/com.deskdeck.server        # stop until next login
```

Changes to `index.html` or `shortcuts.json` don't need a restart. Just reload the iPad. `start-deskdeck.command` runs DeskDeck in a Terminal window instead, for debugging while the service is stopped.

## Project layout

```
deskdeck/
├── server.py           # HTTP server: stats, Claude Code, Now Playing, shortcuts, Dashboard
├── index.html          # the iPad web app (single file, no build step)
├── shortcuts.json      # your buttons and the Dashboard settings
├── install.py          # all-in-one installer
├── install_hooks.py    # adds or removes the Claude Code hooks
├── start-deskdeck.command
└── docs/               # README images
```

## Good to know

- Anyone on your Wi-Fi with the full link (`?k=…`) can press your buttons. To change the key, delete `.token` and restart. For access away from home, use Tailscale rather than opening port 8770.
- Run on different ports with `DESKDECK_PORT=8780 python3 install.py` (the `https` port is the next one up; set `DESKDECK_TLS_PORT` to choose it yourself).
- The `lock` button uses a macOS function Apple doesn't document. If a future macOS removes it, the button falls back to turning the display off, which still locks if your Mac requires a password straight away.

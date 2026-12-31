<h1>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/logo-dark.png">
  <img src="docs/images/logo-light.png" alt="SatNOGS Station Kit" width="480">
</picture>
</h1>

Set up a [SatNOGS](https://satnogs.org) ground station on a Raspberry Pi without menus or typing commands, then watch and manage it from a web page on the Pi.

> **Unofficial.** This is a community add-on, not part of SatNOGS or the Libre Space Foundation. It builds on the official SatNOGS Raspberry Pi image and its own setup tools. A future SatNOGS update could change something it relies on; please open an issue if it breaks.

## What's in it

| Part | What it does |
|---|---|
| **Setup wizard** (`docs/index.html`) | A web form for your station ID, location, SDR, antenna and tokens. It produces two files to copy onto the SD card. |
| **First-boot installer** (`firstboot/vendor-data`) | Runs once on the first boot. It installs SatNOGS, applies your settings, deletes the file holding your tokens, cleans up, and checks the client really starts. |
| **Station dashboard** (`dashboard/satnogs-dash.py`) | A web page on the Pi (port 8080) showing station health, upcoming passes and grades, plus a password-protected **Settings** tab. |
| **Station-side grader** (`grader/`) | Grades each observation's waterfall on the Pi itself, so you can see at a glance which passes had signal. It never votes on SatNOGS. |
| **Node-RED flow** (`node-red/`) | Optional dashboard for people who already run Node-RED and MQTT. |
| **Installer for existing stations** (`install.sh`) | Adds the dashboard and grader to a station that's already running. |

## Add it to an existing station

Already have a SatNOGS station (set up with the current, Docker-based `satnogs-setup`)? On the station Pi:
```
curl -fLO https://raw.githubusercontent.com/Karl-VE6KDX/SatNOGS-Station-Kit/main/install.sh
sudo sh install.sh
```
That adds the **dashboard** and the **station-side grader**, and prints the dashboard's address. It doesn't change your SatNOGS settings or restart the client. Options:

| Command | Does |
|---|---|
| `sudo sh install.sh --dashboard` | dashboard only |
| `sudo sh install.sh --grader` | grader only |
| `sudo sh install.sh --mqtt 192.168.1.50` | also send grades to MQTT (port 1883, topic `satnogs/grade`; change with `--mqtt HOST:PORT --topic TOPIC`) |
| `sudo sh install.sh --remove` | remove both again |

Run it again any time to update.

**Updating from the dashboard** (from v2026.41.0): when a new release is out, the yellow **Update available** banner has an **Update now** button (log in first, with the Pi's SSH password). The Pi downloads the installer from that release's own tag and runs it in the background, the page shows its output, and the dashboard reloads on the new version a minute or two later. Updates wait for a gap between passes; the SatNOGS client keeps running. Settings › **Kit updates** has **Check for updates** and **Update automatically**, which installs each new release by itself when no pass is due in the next 30 minutes (off unless you tick it). Stations on versions before 2026.41.0 need one last update with the command above.

**Watchdogs for remote stations** (Settings › Watchdogs, from v2026.42.0, both off until ticked):
- **Reboot if the Pi freezes:** turns on the Pi's hardware watchdog (systemd `RuntimeWatchdogSec=15`), so a hung Pi reboots by itself.
- **Recover if the network is lost:** a small script (`kit-netwatch`, run every minute by a systemd timer, apart from the dashboard) checks the router and the internet. After 5 minutes without either it restarts the network and the Wi-Fi driver (a Pi 4's can get stuck); after 10 minutes it reboots, but not while the SatNOGS client is recording, at most once an hour and three times a day, so a router that's switched off doesn't keep rebooting the Pi. Its log shows in the card.

## Quick start: a new station

1. **Open the wizard**: [https://karl-ve6kdx.github.io/SatNOGS-Station-Kit/](https://karl-ve6kdx.github.io/SatNOGS-Station-Kit/) (or open `docs/index.html` from a download of this repository).
2. **Fill it in**, choose the extras you want (*Install the station dashboard*, *Install the station-side grader*, optionally with MQTT for Node-RED), and click **Download both (.zip)**.
3. **Flash the official image** with [Raspberry Pi Imager](https://www.raspberrypi.com/software/): *Other specific-purpose OS → SatNOGS → SatNOGS (stable, 64-bit)*. Set a hostname, user, password and SSH in Imager as usual.
4. **Unzip** the download and copy **both** files, `satnogs-seed.yml` and `vendor-data`, to the top level of the card's **bootfs** drive (next to `config.txt`). If Windows offers to format the card, click **Cancel**.
5. **Boot the Pi and wait** about 20–40 minutes. To follow along:
   ```
   tail -f /var/log/satnogs-firstboot.log
   ```
   A successful run ends with the running containers, `Grader installed` and `Dashboard: http://…:8080` lines (if chosen) and `=== Done.`

If a setting is wrong (a typo in your longitude, say), the log ends with `PROBLEM: the SatNOGS client keeps stopping` and the client's own error. Fix it with `sudo satnogs-setup`, or in the dashboard's Settings tab.

## Station dashboard

![Dashboard](docs/images/dashboard.png)
*Dashboard tab on station 3345 (Pi 4, UHF), a minute before a pass: the live pass view, station health, who uses the station, latest grade, last pass waterfall and upcoming passes.*

![Live pass](docs/images/live-pass.png)
*The live pass view during the same pass, zoomed in on the station (the house) and the satellite, with the downlink between them.*

- **Live pass view** (top of the Dashboard): the pass in progress, or the next one with a countdown to AOS. A **globe** centred on your station (the house) shows the satellite (the kit's cubesat logo), its path, its footprint (where it's above the horizon) and a fainter dotted ring where it's above your station's minimum elevation; during a pass an animated downlink runs from the satellite to the station, drawn as what it sends (0s and 1s for data, the satellite's name in Morse for CW, bits of picture for SSTV, sound waves for voice), and the globe zooms in on both (click it to switch to the whole globe and back). A **sky plot** shows the pass across your sky from AOS to LOS. Live figures: LOS countdown, azimuth, elevation, range, Doppler and the point below the satellite; orbit figures: lowest and highest height, inclination, period and the age of the orbit data. **What am I looking at?** explains it all in plain words, for students and visitors. The card opens itself at AOS. Everything is drawn in your browser from the orbit data that comes with each scheduled observation, so it needs no internet in the browser and almost no work from the Pi.
- **Tabs**: **Dashboard** (live pass, station health, who uses the station, latest grade, last pass waterfall, upcoming passes), **Results** (grade history, pictures, digipeater traffic, signal % by satellite), **Scheduler** and **Settings**. The page reopens on Dashboard or Results, whichever you used last.
- **Dashboard tab** (anyone on your home network): the live pass view; CPU temperature, power/under-voltage flags, disk, memory, containers and client state; **Wi-Fi** signal in dBm (green, amber or red), band (2.4 or 5 GHz), the weakest reading of the day, drops in the last 24 hours and the signal at the last AOS (or **Wired** on Ethernet); the station's status on SatNOGS Network and when it last checked in; upcoming passes with countdowns; latest grade with packet and burst markers and the **last pass waterfall** under it. Grade history and signal % per satellite are on **Results**.
- **Who uses this station** (Dashboard, under Station health): operators ranked by station time for the last **Week / Month / Year**, with passes, hours, share of the station's time and the share SatNOGS rated good, plus how much of the time the station was recording. Upcoming passes also show **Scheduled by** (you, or the operator's SatNOGS username, lightly tinted). The history comes from SatNOGS Network a little at a time (8 pages every 20 minutes, newest first, so the week shows within minutes and a busy year by the next day), is kept in `/var/lib/satnogs-dash/usage.json`, and is then topped up with the newest few pages each hour.
- **Pictures** (Results): pictures decoded from your station's recordings, newest first: for example ISS SSTV (the SatNOGS client decodes PD-120 on its own), weather images, or pictures someone else decoded from your audio and attached to the observation. The grader keeps a copy of each picture the client decodes (newest 40, in `/var/lib/satnogs-grader/pictures`), and pictures attached on SatNOGS are found while collecting the station's history. Click one to open it full size.
- **Folding cards and counts**: Upcoming passes, Grade history, Pictures and Signal % by satellite fold away (click the heading). Upcoming passes and Grade history start open, Pictures and Signal % closed; after that each browser remembers how you left them. Headings keep a one-line summary while closed. Upcoming passes shows how many are scheduled and how many fall in the next 24 hours; Grade history shows how many of the station's observations are still waiting to be graded on SatNOGS, linked to that list (checked every 30 minutes, up to 200).
- **Compact cards**: Station health and Latest grade put related readings on one line (they wrap on a phone); problems still show in full.
- **Last pass waterfall** (Dashboard, under Latest grade): the waterfall picture of the latest graded pass, squeezed to fit while keeping short packet bursts visible, with green marks where the grader found packets. Click it to open the full picture. **‹ Older** and **Newer ›** (or the left/right arrow keys) step through the kept passes, and the **waterfall** buttons in Grade history jump to one. **Grade on SatNOGS ↗** (and **Grade ↗** on each history row) opens that observation on SatNOGS Network, where you grade it with one click: SatNOGS only accepts grades through its website, signed in, so the Pi can't grade for you. The grader copies each picture out of the SatNOGS client before it's uploaded and keeps the last 10 (about 2 MB each) in `/var/lib/satnogs-grader/waterfalls`, so nothing is downloaded from SatNOGS. Needs the station-side grader; the first picture appears after the next pass.
- **Scheduler tab**: find upcoming passes your antenna can hear and schedule the ones you tick on SatNOGS Network, and/or switch on automatic hourly scheduling from a priority list (it fills the next 1–6 hours without overlapping anything already scheduled, and never runs during an observation). Passes are grouped by day. As soon as you tick a pass, any pass that overlaps it or is less than a minute from it (the rotator needs time to swing) turns light red; ticking both turns them red, and Schedule waits until you untick one. **Satellites** box: type part of a name, a call sign or a NORAD number to find passes for just those satellites (up to 10, and up to 2 days ahead: SatNOGS only accepts observations that end within about 48 hours); a satellite this station can't schedule says why (for example "transmits on 144.39 MHz; this station's antenna covers 430–440 MHz"). **Type** finds passes by what the transmitter is for: **SSTV pictures**, **APRS / digipeaters**, **voice repeaters**, **telemetry / data** or **CW beacons** (read from each satellite's SatNOGS DB entry), and pre-selects that transmitter on every pass; SSTV and APRS / digipeater searches are short enough to run during a pass and to look 2 days ahead. Each pass shows its transmitter type, a **Good / not graded / Bad bar** from SatNOGS (the same as on SatNOGS's own scheduling page, refreshed daily) and this station's own record (**here 30/41**: passes with a signal of those graded). Transmitters heard on under 10% of graded passes are marked **rarely heard** (by this station's own record after 3 tries, else across SatNOGS; under 20 observations shows **new**), and ones SatNOGS refused permission for on that station are marked **refused here before** (remembered 30 days). **Hide transmitters that rarely have a signal** (on by default) leaves those out; satellites picked by name are always shown. Automatic scheduling has the same switch. **Find passes** on a priority-list row does the same for that satellite. When every pass found is for one satellite, **Transmitter for all passes** above the list sets every row at once (you can still change single rows). Satellites show their SatNOGS DB names (JAMX01 rather than Space-Track's temporary "OBJECT F"): the dashboard reads SatNOGS DB's satellite list once a day. Uses the same login as Settings, the station's own Network API token, and the SatNOGS DB token for orbit data.
- **Other people's stations** (Scheduler → Station): pick any green SatNOGS station (online, available, not testing) from a drop-down, nearest first, and star your favourites so they stay at the top. The Pi works out passes from that station's own location, horizon and antenna range, marks passes already taken there, and pre-ticks the best free ones from your priority list (up to 10) for you to check and schedule. At most 20 per click, never automatic. Observations you schedule elsewhere are listed under **My observations on other stations**. SatNOGS only allows this while one of your own stations is online (green).
- **Polite with SatNOGS**: the dashboard sends your Network API token with its SatNOGS requests (SatNOGS allows 240 an hour with a token, 60 without), checks station status every 5 minutes, and reads each schedule only once per search. Satellites SatNOGS DB marks as frequency violators are labelled on your own station and left out for other stations; if SatNOGS refuses one pass in a batch, the others are still scheduled. **Wait while this station is recording** (Scheduler) is on by default on a Pi 3 and optional on a Pi 4 or 5; Settings always waits.
- **Settings tab**: log in with the Pi's own SSH user and password (a user in the `sudo` group). Four tabs: **Station** (station, radio, rotator and artifact settings and the SatNOGS client version: review the changes and apply them with live output), **Rotator** (rotator test, park, shared rotator), **Decoders** (SSTV pictures, digipeater traffic, grade publishing over MQTT) and **Kit** (updates, watchdogs, user count). Long help text is shortened, with **More…** for the rest. Tokens are never shown, only replaced. Applying is refused while an observation is running or about to start. The last 10 settings files are kept and **Undo last change** restores the previous one.
- **Version and updates**: the header shows the kit version, numbered **YEAR.N.FIX** (`v2026.31.0`; small fixes `v2026.31.1`, `v2026.31.2`; the next release `v2026.32.0`; earlier releases used dates such as `v2026.12.30`, which all count as older, so N always stays above 12). Once a day the Pi checks the `KIT_VERSION` file in this repo; if it's newer, the header shows an orange **Update available** pill and the page gives the one-line update command. Station health also shows the grader's version, since it's installed separately. (The old `VERSION` file stays frozen at `2027.01.03` so stations still on a date-style version see the update.)
- **SatNOGS software updates**: once a day the Pi also checks which client version SatNOGS's own setup tool installs. If the station runs an older one, the header shows an orange **SatNOGS update** pill with instructions (`sudo satnogs-setup` → Update → Apply). The dashboard only reports this; it never updates SatNOGS by itself.
- **SatNOGS client version** (Settings → SatNOGS software): stay on **Stable** (what SatNOGS's setup installs), switch to **Development** (the newest test build, e.g. `2.2-unstable-695`) or pick a specific release. It sets the same `DOCKER_SATNOGS_CLIENT_IMAGE` value as `satnogs-setup` → Advanced → Development. On Development the header shows **SatNOGS dev update** when a newer test build appears; if the client keeps stopping on a chosen version, the dashboard says so and Stable takes you back. Version changes download about 1 GB, so they're only allowed with a 30-minute gap before the next pass.
- **Decode with gr-satellites** (Settings → SatNOGS software): switches on SatNOGS's own gr-satellites add-on, which decodes many more satellites than the built-in decoders and uploads the extra frames to SatNOGS with each observation. It sets `gr_satellites_enabled` (satnogs-setup → Advanced → Addons) **and** the radio's signal feed `udp_dump_host` that gr-satellites needs, which that menu leaves empty. Station health shows whether it's on. Tested on a Pi 4 (2009: COLIBRI-S frames decoded on the first day); try it on a Pi 3 with care.
- **GR tick** (Scheduler → Priority list): gr-satellites only hears the slice of radio around the transmitter a pass was scheduled on, and only knows satellites by their NORAD number. With a satellite's **GR** box ticked (the default for every satellite gr-satellites knows), passes use the transmitter on a gr-satellites frequency, preferring the data mode over CW (for example COLIBRI-S's GFSK 9k6 rather than its CW beacon, INNOCUBE's 435.950 telemetry rather than its 437.020 CW). Satellites it doesn't know show a dash. Those transmitters are marked **GR** in the drop-downs, and passes gr-satellites will decode on this station get a purple **GR** badge. The ticks need *Decode with gr-satellites* on; on other people's stations they still pick the gr-satellites frequency. The satellite list comes from gr-satellites 5.9.0 (the version in the SatNOGS client); satellites listed there under a temporary NORAD number (such as AEPEX) won't match until gr-satellites updates.
- **Delete passes in the way** (Scheduler → Find passes, this station): a pass that overlaps something already scheduled on your station shows what's in the way (observation number, satellite, who scheduled it) with a **Delete** button. Each delete asks you first and can't be undone. It works like the SatNOGS website: the station owner may delete any *future* observation on their own station (SatNOGS refuses passes that have started), so it's offered only on your own station, never on other people's. Deletes are listed in the Scheduler log.
- **Small searches during passes**: with *Wait while this station is recording* ticked, a search for satellites picked in the Satellites box (up to 10) still runs during a pass, since it only works out a handful of orbits. A full search of every satellite still waits.
- **SSTV pictures** (Settings): after each pass of a satellite on your list (ISS, UmKA-1, VIZARD-meteo, Monitor-3/4, UTMN2, JAMX01 and more by default; add any NORAD number), the station-side grader hands the pass recording to `kit_sstv.py` inside the SatNOGS client, at the lowest priority, one at a time. It finds every picture in the recording in **Robot 36/72, Martin 1/2, Scottie 1/2/DX and PD 90/120/180**, straightens slanted ones, and throws away "pictures" that are only noise (neighbouring rows of a real picture look alike). Pictures show in the dashboard's Pictures box and, if you leave *Also upload them* ticked, are added to the observation on SatNOGS like any decoded data. Schedule the satellite's SSTV or FM transmitter: other modes don't record FM audio, and the decoder says so instead of trying. It changes no SatNOGS settings (no post-observation script, no Apply) and needs the station-side grader. The card lists the last few checks and what each found. A 10-minute recording takes a few seconds on a Pi 4.
- **Rotator test** (Settings): read where the rotator points, send it to an azimuth/elevation (or N/E/S/W/Up), Stop, or Park, without waiting for a pass. Commands go through the SatNOGS client container with the rotator settings it is actually running with, and open the rotator exactly as the client does in a pass (by Hamlib model **name**), so a working test means passes will move it too. If the saved settings haven't been applied yet, or the model is a number the client can't use, the test says so. **Park position**: save an azimuth/elevation and Park goes there on any rotator; without one, Park asks the controller for its own park position. Locked during a pass and for 10 minutes before one; opening Settings never touches the rotator. **Park after each pass**: tick it and the station parks the rotator 30 s after each of its passes, unless the next pass starts within 10 minutes (or, on a shared rotator, the other station has it).
- **Shared rotator** (Settings): one rotator for two stations, for example a VHF and a UHF yagi on one mast, first come, first served. On the station with the controller's USB cable choose **Has the rotator: share it** (controller model, device, baud, and the other station's number); on the other choose **Uses the rotator of another station** (`host:4533`, and the host's station number). **Save and apply** points each station's SatNOGS client at the shared rotator (`ROT_MODEL_NETROTCTL`); during a pass it waits until the pass ends. The host runs Hamlib's `rotctld` on the controller (installed the first time) and a small broker on port 4533: the first station to move the rotator holds it until its pass ends, and the other station's moves are answered but not passed on, so it still records with the antenna wherever the first pass points it. Each station counts the other's passes as taken when scheduling. The card shows who has the rotator and a log (who connected, took it and gave it back, and any `rotctld` errors), and a header pill shows it on every page: **shared with**, **in use here**, **in use by** the other station, or a problem. Keep port 4533 on your LAN.
- **Rotator settings**: **Rotator model** is a list of every rotator the SatNOGS client's Hamlib knows (read from the client, shown as "Yaesu – GS-232B (603)", common ones first, type to filter) and saves the name the client needs (`ROT_MODEL_GS232B`); typed numbers such as 601 are turned into names. **Rotator baud** must match the controller (it shows its speed at start-up); if it isn't set the client talks at 19200, which many GS-232 controllers (often 9600) don't answer. For a USB/serial controller the port is its device (`/dev/ttyUSB0`, or the fixed name under `/dev/serial/by-id/`); for a rotctld elsewhere, `ROT_MODEL_NETROTCTL` and `host:port`. The Rotator test uses the same model, port and speed rules as the client and says when saved settings aren't applied yet.
- **Client safety net** (grader): if Docker failed to start the SatNOGS client (typically after a reboot, when a USB rotator wasn't ready yet), the grader starts it again once its devices exist and Station health says when and why. A client someone stopped on purpose is left alone. When the client can't start, the dashboard shows Docker's reason in plain words.
- **Header**: stays at the top while you scroll (on a phone, just the tabs).
- **Kit user count** (Settings): stations' daily update check reads the version file attached to the latest GitHub release, whose download count shows roughly how many stations run the kit. Nothing about the station is sent. Untick **Count this station** to read the repository copy instead, which isn't counted.
- **Digipeater traffic** (Results, switched on in Settings): the APRS and AX.25 packets your station hears through satellite digipeaters: the ISS (on 437.825 MHz since 2026; it used 145.825), ERMINAZ-2U on 435.900 MHz and about 25 more (the list is read from SatNOGS DB once a day). Each packet shows who sent it, its path, and what it carried: positions (plain, compressed and Mic-E, with grid square and distance from your station), messages and status text. Positions go on a map (OpenStreetMap; it loads in your browser only when you open the card). Choose 24 h, 7 days or 30 days, and hide or show the satellites' own beacons. The station-side grader keeps each pass's frames while this is on; the last week's passes also come from SatNOGS, using the history pages the dashboard already reads. **Also send each new packet to MQTT** publishes them as JSON (default topic `satnogs/<station>/digi`) to the broker set under Grade publishing, for Node-RED. Nothing is sent to APRS-IS.
- **Telemetry from space** (Results, switched on in Settings → Decoders): what the satellites say about themselves (battery charge, voltages, currents, temperatures, modes, uptime) decoded from the packets your station receives, using SatNOGS's own decoders (satnogs-decoders, about 220 satellites, installed into the dashboard's folder straight from PyPI and checked; updated monthly). Each satellite gets a row of tiles with its key readings, a small chart of how one reading changed, the time it was last heard and an **All values** list. Values are converted to real units with the same formulas as SatNOGS's own telemetry dashboards (dashboard.satnogs.org, read weekly), uptimes are shown as days and hours, and readings that can't be real (a 52 A battery, a 2366 °C board) are marked **out of range** instead of shown on the tiles. Decoding runs at the lowest priority, a couple of minutes after each pass. **Re-fetch last 7 days** reads the station's recent observations from SatNOGS and decodes them again, with progress shown. **Show on Results** tick boxes pick which satellites appear (newly heard ones start ticked).
- **Classroom view** (`http://<station>:8080/view`, or **Full-screen view** on the live pass card): a page made for a TV or projector, with just the live pass (globe, sky plot, countdown and live figures) and, underneath, up to 8 telemetry readings from the satellite going over. Between passes it counts down to the next one; it follows the station by itself, and **Full screen** hides the browser's bars.
- **Colours**: the **◐ Auto / ● Dark / ○ Light** button in the header picks the colours for that browser. Auto follows the device's own Light/Dark setting.
- **Phones and tablets**: the dashboard fits iPhone and iPad screens (down to a 320-pixel-wide iPhone SE): on a phone, passes are shown as short cards instead of wide tables, fields don't zoom when tapped, and colours work on older iPhones and iPads (before iOS 17.5) too.
- **Grade publishing (MQTT)** card in Settings: turn sending grades to your MQTT broker on or off, set the broker, port, topic and an optional login, and **Send test message** to check it reaches Node-RED. Saving restarts only the grader, never the SatNOGS client. The dashboard's Station health shows whether the grader is running, where grades go and when the last one was sent (or why sending failed).

![Classroom view](docs/images/classroom.png)
*The classroom view (`/view`) during a CANVAS pass: the live pass and CANVAS's own readings underneath.*

![Scheduler](docs/images/scheduler.png)
*Scheduler tab: automatic hourly scheduling, Find passes (this station or any other green station), the passes found with their transmitter type and transmitter, and the priority list.*

![Settings](docs/images/settings.png)
*Settings → Station: station, radio, rotator and artifact settings and the SatNOGS client version. Tokens are never shown. The **Rotator**, **Decoders** and **Kit** tabs hold the rotator test and shared rotator, SSTV pictures, digipeater traffic and MQTT, and updates, watchdogs and the user count.*

![Settings, Kit tab](docs/images/settings-kit.png)
*Settings → Kit: updates from the dashboard, the watchdogs for remote stations, and the kit user count.*

**On an existing station**, use `install.sh` (see [Add it to an existing station](#add-it-to-an-existing-station)), or install just the dashboard by hand:
```
curl -fLO https://raw.githubusercontent.com/Karl-VE6KDX/SatNOGS-Station-Kit/main/dashboard/satnogs-dash.py
sudo python3 satnogs-dash.py --install
```
Remove it with `sudo python3 /usr/local/sbin/satnogs-dash --uninstall`.

**Security:** the page is plain HTTP, like a router's own settings page, so your password crosses your home network unencrypted. Keep it on your home network and **never forward port 8080** on your router.

The dashboard uses only the Python standard library, does work only while someone has the page open, and runs at low priority so it can't disturb recordings.

## Station-side grader

New stations get it from the wizard's *Install the station-side grader* option; existing stations from `install.sh` (above). Manual steps and details are in [`grader/README.md`](grader/README.md). Once installed, grades appear in the dashboard automatically; MQTT (for Node-RED) is optional.

## How the first-boot installer works

The SatNOGS image uses cloud-init, which reads files from the boot partition. Raspberry Pi Imager writes `user-data` there; this kit adds `vendor-data`, a cloud-config file that:

1. uses `bootcmd` (Imager's `user-data` already uses `runcmd`, which would replace ours) to install a small one-off service;
2. that service waits for the network and clock, then runs `satnogs-setup --install --no-config` (the normal SatNOGS install, without the menu);
3. writes `config.yml` from `satnogs-seed.yml` and applies it with the same step as *Exit* in `satnogs-setup`;
4. deletes the seed file, removes the older Docker images the card ships with (about 4 GB), optionally installs the grader and the dashboard, and checks that the client stays running.

`vendor-data` is a cloud-config file rather than a shell script, so it still works if it was saved through Windows Notepad with Windows line endings.

## Tested on

- Raspberry Pi 4 Model B with the SatNOGS stable image (64-bit), December 2026, RTL-SDR, fixed antenna (new station from the wizard and first-boot installer).
- Raspberry Pi 3 Model B (station 1920) with the SatNOGS stable image, December 2026, RTL-SDR, VHF dipole array, added to an existing station with `install.sh`. The dashboard, Scheduler and grader all run fine on it; LRPT weather-satellite passes can be too heavy for a Pi 3, so leave those to a Pi 4.
- Raspberry Pi 4 with an Airspy Mini on SatNOGS client 2.2-695 (station 342, reported by EA5WA, who also found and reported the busy-station pass-list bug fixed in 2026.12.24).
- Reports from Pi 5 and other SDRs are very welcome. Please open an issue with what worked or didn't.

## Never commit secrets

`satnogs-seed.yml` and `config.yml` contain your SatNOGS API tokens. The `.gitignore` here blocks them; please don't attach them to issues either. If a token is ever exposed, regenerate it on network.satnogs.org (and db.satnogs.org for the artifacts token).

## Contributing

Issues and pull requests are welcome, especially hardware test reports, SDR presets with confirmed settings, and fixes after SatNOGS updates.

**Working on the code.** The dashboard is edited as separate parts in `dashboard/src/` (`app.py`, `page.html`, `page.css`, `page.js`). `python3 tools/build.py` joins them into `dashboard/satnogs-dash.py` (the single file stations install) and refreshes the copies inside `firstboot/vendor-data` and the setup wizard (`docs/index.html`). `python3 tools/build.py --version 2026.34.0` sets a new version everywhere first. `python3 -m unittest discover -s tests` runs the checks (needs PyYAML; sgp4 and Node.js are used when present). GitHub runs the same checks on every pull request.

## Licence and credits

GPL-3.0, the same licence as the SatNOGS setup script. See [LICENSE](LICENSE).

The SSTV decoder (`grader/kit_sstv.py`) follows the mode timings and method of [colaclanth/sstv](https://github.com/colaclanth/sstv) (GPL-3.0), rewritten to run quickly on a Raspberry Pi.

Built by Karl VA6RPI. SatNOGS, its image, client and setup tools are by the [Libre Space Foundation](https://libre.space/) and the SatNOGS community.

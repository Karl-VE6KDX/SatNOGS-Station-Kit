# Station-side grader

Grades each observation on the station Pi, as soon as its waterfall is complete, before the client uploads it. Results are JSON files the station dashboard shows automatically. Optionally they're also published to MQTT for Node-RED.

**It never votes on SatNOGS.** Votes stay with you (or other users) on network.satnogs.org.

## How it decides

`grade_obs.py` runs three checks on the waterfall image:

- **a)** a wide centre band, compared with the rest of each row;
- **b)** a narrow centre band that must beat the off-centre bands by 2x;
- **c)** a 12-row "packet window" score, centre minus off-centre.

Rows where (b) and (c) agree are the strongest evidence of packets. The verdict is `signal`, `possible` or `no_signal`, with a confidence. Full-width bursts (interference) are recorded separately; the dashboard flags bursts repeating every 14–20 s as a likely local 433 MHz sensor (weather stations, for example).

## Install (on the station Pi)

The easy way, from the repository's top folder:
```
curl -fLO https://raw.githubusercontent.com/Karl-VE6KDX/SatNOGS-Station-Kit/main/install.sh
sudo sh install.sh --grader
```
Add `--mqtt <broker address>` to also send grades to MQTT. The manual steps below do the same thing.

### Manual install

Copy the three files to the Pi (from your PC, in the folder you downloaded them to):
```
scp grade_obs.py grade_watcher.py satnogs-grade-publisher.service pi@<pi-address>:
```
Then on the Pi:
```
sudo install -m 755 grade_obs.py /var/lib/docker-bindmounts/satnogs_satnogs-client/opt/satnogs-non-free/grade_obs.py
sudo mkdir -p /var/lib/docker-bindmounts/satnogs_satnogs-client/opt/satnogs-non-free/grades
# the grader runs inside the SatNOGS container as uid 500, so it must own the grades folder
sudo chown -R 500:500 /var/lib/docker-bindmounts/satnogs_satnogs-client/opt/satnogs-non-free/grades
sudo install -m 755 grade_watcher.py /usr/local/bin/grade_watcher.py
sudo install -m 644 satnogs-grade-publisher.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now satnogs-grade-publisher
```
Check it's watching:
```
sudo journalctl -u satnogs-grade-publisher -f
```
After the next pass you'll see `grading obs …`, and the grade appears in the dashboard.

Test the grader on any waterfall PNG without touching the station:
```
python3 grade_obs.py --file waterfall.png
```

## Optional: MQTT for Node-RED

Create `/etc/default/satnogs-grade-publisher`:
```
MQTT_HOST=192.168.1.50
MQTT_PORT=1883
MQTT_TOPIC=satnogs/grade
# MQTT_USER=
# MQTT_PASS=
```
Install the client tools (`sudo apt install mosquitto-clients`) and restart: `sudo systemctl restart satnogs-grade-publisher`. Published results move to `grades/sent/`; the dashboard reads both folders.

Without `MQTT_HOST`, nothing is published and the results simply stay in the `grades` folder. If the station dashboard is installed, you can change all of this in its Settings tab (Grade publishing card) instead of editing the file.

## Load

Before grading, the watcher also copies the waterfall picture to `/var/lib/satnogs-grader/waterfalls/<obs id>.png` for the dashboard's **Last pass waterfall** box, keeping the newest 10 (set `WATERFALL_KEEP=0` in the settings file to turn this off).

The watcher checks for new waterfalls every 5 seconds with one `docker exec`, and grading one waterfall takes a few seconds. On a Pi 3 you can set `POLL_SECONDS=15` in the file above to make it lighter still.

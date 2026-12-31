#!/bin/sh
# SatNOGS Station Kit: add the dashboard and/or the station-side grader to an
# EXISTING SatNOGS station (Docker-based setup). Safe to run again to update.
#
#   curl -fLO https://raw.githubusercontent.com/Karl-VE6KDX/SatNOGS-Station-Kit/main/install.sh
#   sudo sh install.sh                      # dashboard + grader
#   sudo sh install.sh --dashboard          # dashboard only
#   sudo sh install.sh --grader             # grader only
#   sudo sh install.sh --mqtt 192.168.1.50  # also send grades to MQTT (port 1883, topic satnogs/grade)
#        options: --mqtt HOST[:PORT]  --topic TOPIC
#   sudo sh install.sh --remove             # remove both again
#
# It never changes your SatNOGS settings and doesn't restart the SatNOGS client.

set -e

BASE=${KIT_BASE:-https://raw.githubusercontent.com/Karl-VE6KDX/SatNOGS-Station-Kit/main}
CONTAINER=satnogs_satnogs-client
NF=${KIT_NF:-/var/lib/docker-bindmounts/satnogs_satnogs-client/opt/satnogs-non-free}
ETC_DEFAULT=${KIT_ETC_DEFAULT:-/etc/default/satnogs-grade-publisher}
UNIT_DIR=${KIT_UNIT_DIR:-/etc/systemd/system}
BIN_DIR=${KIT_BIN_DIR:-/usr/local/bin}

say()  { printf '%s\n' "$*"; }
kitver() { for f in "$@"; do [ -f "$f" ] && sed -n 's/^KIT_VERSION = "\([0-9.]*\)".*/\1/p' "$f" && return; done; echo "?"; }
ok()   { printf '  \033[32mOK\033[0m  %s\n' "$*"; }
fail() { printf '\n\033[31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

DO_DASH=; DO_GRADER=; REMOVE=; MQ_HOST=; MQ_PORT=1883; MQ_TOPIC=satnogs/grade
while [ $# -gt 0 ]; do
	case "$1" in
	--dashboard) DO_DASH=1 ;;
	--grader) DO_GRADER=1 ;;
	--remove|--uninstall) REMOVE=1 ;;
	--mqtt) shift; [ -n "$1" ] || fail "--mqtt needs a broker address"
		MQ_HOST=${1%%:*}; [ "$MQ_HOST" != "$1" ] && MQ_PORT=${1#*:} ;;
	--topic) shift; MQ_TOPIC=$1 ;;
	-h|--help) sed -n '2,13p' "$0"; exit 0 ;;
	*) fail "unknown option '$1' (try --help)" ;;
	esac
	shift
done
[ -z "$DO_DASH$DO_GRADER" ] && DO_DASH=1 && DO_GRADER=1
[ -n "$MQ_HOST" ] && DO_GRADER=1

[ "$(id -u)" -eq 0 ] || fail "please run with sudo:  sudo sh install.sh $*"

# ---------- remove ----------
if [ -n "$REMOVE" ]; then
	say "Removing the SatNOGS Station Kit add-ons..."
	if [ -f /usr/local/sbin/satnogs-dash ]; then
		python3 /usr/local/sbin/satnogs-dash --uninstall >/dev/null 2>&1 || true
		ok "dashboard removed"
	fi
	if [ -f "$UNIT_DIR/satnogs-grade-publisher.service" ]; then
		systemctl disable --now satnogs-grade-publisher >/dev/null 2>&1 || true
		rm -f "$UNIT_DIR/satnogs-grade-publisher.service" "$BIN_DIR/grade_watcher.py" "$NF/grade_obs.py" "$NF/kit_sstv.py" "$NF/kit_meteor.py" /var/lib/satnogs-grader/sstv.json /var/lib/satnogs-grader/digi.json
		systemctl daemon-reload
		ok "grader removed (past grades kept in $NF/grades)"
	fi
	exit 0
fi

# ---------- checks ----------
say "SatNOGS Station Kit installer"
command -v docker >/dev/null 2>&1 || fail "Docker isn't installed. This needs a SatNOGS station set up with the current satnogs-setup (Docker-based)."
docker inspect "$CONTAINER" >/dev/null 2>&1 || fail "no '$CONTAINER' container found. Is this a SatNOGS station set up with satnogs-setup? (check: sudo docker ps)"
command -v python3 >/dev/null 2>&1 || fail "python3 is missing"
command -v curl >/dev/null 2>&1 || fail "curl is missing (sudo apt install curl)"
ok "SatNOGS client container found"

if [ -n "$MQ_HOST" ]; then
	echo "$MQ_HOST"  | grep -q -x -E '[A-Za-z0-9.-]{1,100}'   || fail "MQTT broker '$MQ_HOST' doesn't look like an address"
	echo "$MQ_PORT"  | grep -q -x -E '[0-9]{1,5}'            || fail "MQTT port '$MQ_PORT' isn't a number"
	echo "$MQ_TOPIC" | grep -q -x -E '[A-Za-z0-9/_.-]{1,100}' || fail "MQTT topic '$MQ_TOPIC' may only use letters, digits and / _ . -"
fi

TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
get() {	# download $1 (path in the repository) to $TMP and check it's Python/systemd, not an error page
	curl -fsSL "$BASE/$1" -o "$TMP/$(basename "$1")" || fail "couldn't download $1 from $BASE"
}

# ---------- grader ----------
if [ -n "$DO_GRADER" ]; then
	say ""; say "Installing the station-side grader..."
	[ -d "$NF" ] || fail "$NF not found; is the SatNOGS client set up with satnogs-setup?"
	get grader/grade_obs.py; get grader/grade_watcher.py; get grader/kit_sstv.py; get grader/satnogs-grade-publisher.service
	python3 -m py_compile "$TMP/grade_obs.py" "$TMP/grade_watcher.py" "$TMP/kit_sstv.py" 2>/dev/null || fail "downloaded grader files look damaged; try again"
	install -m 755 "$TMP/grade_obs.py" "$NF/grade_obs.py"
	install -m 755 "$TMP/kit_sstv.py" "$NF/kit_sstv.py"     # SSTV decoder; off until switched on in the dashboard
	install -m 755 "$TMP/grade_watcher.py" "$BIN_DIR/grade_watcher.py"
	# the grader runs inside the SatNOGS container as its own user, so that user must own the grades folder
	CU=$(docker exec "$CONTAINER" id -u 2>/dev/null || echo 500); CG=$(docker exec "$CONTAINER" id -g 2>/dev/null || echo 500)
	mkdir -p "$NF/grades/sent"
	chown -R "${CU:-500}:${CG:-500}" "$NF/grades"
	ok "grader files installed; grades folder owned by the container user ($CU)"
	if [ -n "$MQ_HOST" ]; then
		printf '# Settings for the station-side grader\nMQTT_HOST=%s\nMQTT_PORT=%s\nMQTT_TOPIC=%s\n' "$MQ_HOST" "$MQ_PORT" "$MQ_TOPIC" > "$ETC_DEFAULT"
		if ! command -v mosquitto_pub >/dev/null 2>&1; then
			say "  installing mosquitto-clients for MQTT..."
			DEBIAN_FRONTEND=noninteractive apt-get install -y mosquitto-clients >/dev/null 2>&1 \
				|| say "  WARNING: couldn't install mosquitto-clients; run: sudo apt install mosquitto-clients"
		fi
		ok "grades will also go to mqtt://$MQ_HOST:$MQ_PORT/$MQ_TOPIC"
	elif [ ! -f "$ETC_DEFAULT" ]; then
		printf '# Settings for the station-side grader\n# MQTT_HOST=   (empty: no MQTT, grades stay on the Pi for the dashboard)\n' > "$ETC_DEFAULT"
	fi
	install -m 644 "$TMP/satnogs-grade-publisher.service" "$UNIT_DIR/satnogs-grade-publisher.service"
	systemctl daemon-reload
	systemctl enable satnogs-grade-publisher >/dev/null 2>&1
	systemctl restart satnogs-grade-publisher
	sleep 2
	systemctl is-active --quiet satnogs-grade-publisher && ok "grader running; it grades each pass a few minutes after it ends" \
		|| say "  WARNING: the grader didn't start; see: sudo journalctl -u satnogs-grade-publisher -n 20"
fi

# ---------- dashboard ----------
if [ -n "$DO_DASH" ]; then
	say ""; say "Installing the station dashboard..."
	if ! python3 -c "import sgp4" 2>/dev/null; then
		say "  installing python3-sgp4 (orbit maths for the Scheduler page)..."
		DEBIAN_FRONTEND=noninteractive apt-get install -y python3-sgp4 >/dev/null 2>&1 \
			|| say "  WARNING: couldn't install python3-sgp4; the Scheduler page won't work until: sudo apt install python3-sgp4"
	fi
	get dashboard/satnogs-dash.py
	python3 -m py_compile "$TMP/satnogs-dash.py" 2>/dev/null || fail "downloaded dashboard looks damaged; try again"
	python3 "$TMP/satnogs-dash.py" --install >/dev/null 2>&1 || fail "the dashboard didn't install; see: sudo journalctl -u satnogs-dash -n 20"
	ok "dashboard $(kitver "$TMP/satnogs-dash.py") running"
fi

# ---------- done ----------
IP=$(hostname -I 2>/dev/null | awk '{print $1}')
say ""
say "Done. SatNOGS Station Kit $(kitver "$TMP/satnogs-dash.py" "$TMP/grade_obs.py")"
[ -n "$DO_DASH" ] && say "  Dashboard: http://${IP:-<pi-address>}:8080   (Settings tab: log in with this Pi's SSH user and password)"
[ -n "$DO_DASH" ] && say "  Keep it on your home network; never forward port 8080 on your router."
[ -n "$DO_GRADER" ] && say "  Grader log: sudo journalctl -u satnogs-grade-publisher -f"
say "  Run this again any time to update. To remove: sudo sh install.sh --remove"

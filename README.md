# nix-cluster
NixOS based k3s cluster deployed for IEEE-TAMU.

## Bootstrapping a wyse host
`nix run github:nix-community/nixos-anywhere -- --generate-hardware-config nixos-facter ./hardware/bootstrap.json --flake .#bootstrap --target-host nixos@<ip-address> --build-on-remote --env-password`

## Adding the bootstrapped host to the secrets file
`ssh-keyscan <ip-address> | ssh-to-age`

Add the scanned age key to the .sops.yaml file and reencrypt the secrets file with `sops updatekeys hosts/secrets.yaml`

## Deploying the cluster
`nixos-rebuild switch -s --use-remote-sudo --fast --flake .#<server-name> --target-host root@<ip-address> --build-host root@<ip-address> --verbose`

## Remote access (WireGuard)

`ieee-tamu-8J` runs a WireGuard server for access to the `192.168.1.0/24` LAN from the campus network. It is intentionally not exposed to the public internet: the router only needs to forward WAN UDP `51820` to `192.168.1.11`.

The server key and a shared preshared key live in `hosts/secrets.yaml` as `wg_server_private_key` and `wg_preshared_key`. Clients do not need accounts; each device gets a WireGuard keypair and a tunnel address. Peers are tracked in `hosts/wireguard-peers.json`; the `ieee-tamu-8J` configuration turns that file into WireGuard peers.

Generate a new client config with:

```bash
./scripts/wireguard-client.sh add caleb-phone
```

This generates the keypair, allocates the next `10.99.0.x` address, updates `hosts/wireguard-peers.json`, and writes `wireguard-clients/caleb-phone.conf` (mode `0600`, ignored by git). It then prints the commit/push/deploy commands. The server must be redeployed before the new config can connect.

Other commands:

```bash
./scripts/wireguard-client.sh list
./scripts/wireguard-client.sh revoke caleb-phone
```

`revoke` removes the peer from `hosts/wireguard-peers.json`; redeploy `ieee-tamu-8J` to apply it. The script needs `sops` access to the server key and preshared key, so run it from a machine that can decrypt `hosts/secrets.yaml`.

A generated client config looks like this (keep it at `/etc/wireguard/ieee-tamu.conf`, mode `0600`):

```ini
[Interface]
PrivateKey = <client private key>
Address = 10.99.0.2/32

[Peer]
PublicKey = <server public key>
PresharedKey = <preshared key>
Endpoint = 10.125.185.49:51820
AllowedIPs = 192.168.1.0/24, 10.99.0.0/24
PersistentKeepalive = 25
```

Then `wg-quick up ieee-tamu`. Only the IEEE LAN is routed through the tunnel; other traffic stays on the campus network. The server source-NATs tunnel traffic onto the LAN, so no routes need to be added to the other cluster hosts, and the router at `192.168.1.1` is reachable too.

The endpoint uses the router IP directly to avoid depending on DNS. If campus Wi-Fi blocks UDP `51820`, change `ieee-tamu.wireguard.listenPort` and the router forward to UDP `443`.

## Lounge music

`ieee-tamu-5B` runs a headless mpv player for the speakers in the officer lounge. The Discord bot talks to it through a small HTTP API:

```
/play  ->  discord bot  ->  http://192.168.1.10:8787  ->  mpv + yt-dlp  ->  speakers
```

The player starts automatically as `lounge-music-mpv.service`; the control API is `lounge-music-agent.service`. mpv runs at 100% by default (configurable with `ieee-tamu.lounge-music.maxVolume`) and the service best-effort sets common ALSA controls to 100% on startup; use the volume knob on the speakers for coarse loudness. Audio is normalized with ffmpeg's `dynaudnorm` filter by default to even out quiet and loud tracks; disable or tune it with `ieee-tamu.lounge-music.audioFilter`. The Discord bot's `/volume` and `/mute` commands control mpv's software volume. If you need to adjust the hardware mixer once, run `alsamixer` on the host.

Useful commands on the host:

```bash
systemctl status lounge-music-mpv lounge-music-agent
journalctl -u lounge-music-mpv -f
mpv --audio-device=help           # list output devices
speaker-test -c 2 -t sine -l 1    # test the default analog output
curl -s http://localhost:8787/health
```

If YouTube starts asking for sign-in or bot verification, export a Netscape-format `cookies.txt` from a logged-in browser and point `ieee-tamu.lounge-music.ytdlpCookiesFile` at a sops secret containing it.

The control API is unauthenticated unless `ieee-tamu.lounge-music.tokenFile` is set (for example to a sops-nix secret containing a bearer token). Keep port 8787 on the trusted campus LAN. To enable auth, add a sops secret on the node, point `ieee-tamu.lounge-music.tokenFile` at `config.sops.secrets.<name>.path`, and set the same value as `MUSIC_AGENT_TOKEN` in `cluster-infra/secrets/discord.yaml`.

Finished tracks are pruned from mpv's playlist on the next control/status call, and stale entries are cleared before starting a new track while idle. This keeps the 25-track limit scoped to the current and upcoming tracks.

Spotify links are not supported yet. Only YouTube, YouTube Music, SoundCloud, and Bandcamp URLs (plus free-text search) are accepted. YouTube playlists are expanded up to `ieee-tamu.lounge-music.maxQueueLength` entries (25 by default). yt-dlp is pinned to the `visionos` player client because YouTube's default TVHTML5 URLs return 403 for some videos.

### Laptop audio over SonoBus

`ieee-tamu-5B` also runs a headless SonoBus receiver so a laptop can stream
audio to the lounge speakers. The receiver listens on UDP `43210`, uses the
group `ieee-tamu-lounge` (password in `hosts/ieee-tamu-5B.nix`), and mutes its
own input so it only plays audio sent by the laptop. Peer discovery uses the
public SonoBus server at `aoo.sonobus.net:10998` by default; the server only
helps peers find each other, and audio is sent directly over UDP.

SonoBus audio is **not encrypted**. Over the public internet, use the WireGuard
VPN or another encrypted tunnel if the audio is sensitive.

ALSA `dmix` is enabled so SonoBus and mpv can both hold the analog output open.
The music agent watches the receiver's firewall counters. While audio is
arriving:

- `GET /status` includes `"sonobus": {"active": true, ...}`.
- mpv is paused automatically (it resumes after 10 seconds without audio).
- `POST /play` returns `409` with a message until the stream stops.

Useful commands on the host:

```bash
systemctl status lounge-sonobus lounge-sonobus-activity
journalctl -u lounge-sonobus -f
cat /run/lounge-sonobus/activity.json
```

On the laptop, configure SonoBus with:

- Group: `ieee-tamu-lounge`
- Password: the `sonobus.groupPassword` value from `hosts/ieee-tamu-5B.nix`
- Connection server: `aoo.sonobus.net` (default port `10998`)
- Optional fixed UDP port: `43211` (the receiver uses `43210`)
- Input: the audio you want to stream
- Output: local speakers/headphones if you want to monitor, otherwise any
  device (the receiver sends no audio back)

To use SonoBus from outside the IEEE LAN, forward **UDP 43210** on
`ieee-tamu.engr.tamu.edu` to `192.168.1.10:43210`. Keep the external port at
`43210`; SonoBus advertises that port to its peers. The laptop's own
firewall/NAT must also allow return UDP traffic; if that is not possible, use
the WireGuard VPN instead.

The public server is normally sufficient. If it is unavailable, set
`ieee-tamu.lounge-music.sonobus.localServer.enable = true` to run the bundled
AOO server on TCP/UDP `10998`, and point `sonobus.server` at that host. The
local server is disabled by default.

## Lounge officer presence

An ESP32 with an LM393 light sensor is connected by USB to `ieee-tamu-5B` (CP2102
adapter, USB path `1-1.3`). The ESP32 has no Wi-Fi or HTTP code; it prints presence
lines on its serial port:

```text
PRESENCE:PRESENT
PRESENCE:EMPTY
```

The `lounge-presence` service reads the serial line and posts to the Discord bot
at `http://192.168.1.10/officer-status` with the bearer key from
`hosts/secrets.yaml` (`officer_status_api_key`). The bot keeps one embed updated
in `#officer-hours` and marks the sensor offline after 90 seconds without a
heartbeat.

A udev rule creates `/dev/lounge-presence` and sets its group:

```udev
SUBSYSTEM=="tty", ENV{ID_PATH}=="pci-0000:00:15.0-usb-0:1.3:1.0", SYMLINK+="lounge-presence", GROUP="lounge-presence", MODE="0660"
```

The rule pins the physical USB port so another CP2102 cannot be mistaken for the
sensor. If the ESP32 is moved to a different port, update `ieee-tamu.lounge-presence.usbPath`
in `hosts/ieee-tamu-5B.nix`. If the serial device is missing, the service retries
every 5 seconds and the Discord embed goes offline.

Useful commands on the host:

```bash
systemctl status lounge-presence
journalctl -u lounge-presence -f
ls -l /dev/lounge-presence
```

The ESP32 firmware and wiring notes are in
`discord/firmware/lounge-light-sensor`.

## Printing

`ieee-tamu-5B` also runs CUPS for the Brother MFC-7360N in the officer lounge. The printer is network-attached at `192.168.1.38` (`lpd://192.168.1.38/binary_p1`). The Discord bot talks to a small HTTP API rather than CUPS directly:

```
/print  ->  discord bot  ->  http://192.168.1.10:8788  ->  lp  ->  Brother MFC-7360N
```

The module is `ieee-tamu.printing`; CUPS is `cups.service` and the control API is `print-agent.service`. It accepts PDF, PNG, JPEG, and plain-text files up to 10 MB and 20 copies per request. Printer state and queued jobs are available from `GET /status`; jobs can be cancelled with `POST /cancel`.

Useful commands on the host:

```bash
systemctl status cups print-agent
journalctl -u print-agent -f
lpstat -p Brother_MFC-7360N
lpstat -W not-completed -o Brother_MFC-7360N
lp -d Brother_MFC-7360N /path/to/test.pdf
curl -s http://localhost:8788/health
```

The control API is unauthenticated unless `ieee-tamu.printing.tokenFile` is set (for example to a sops-nix secret containing a bearer token). Keep port 8788 on the trusted campus LAN. To enable auth, add a sops secret on the node, point `ieee-tamu.printing.tokenFile` at `config.sops.secrets.<name>.path`, and set the same value as `PRINT_AGENT_TOKEN` in `cluster-infra/secrets/discord.yaml`.

### Virtual duplex

The printer has no hardware duplexer, so the agent supports manual whole-stack duplex:

1. Print all front sides as one stack.
2. Remove the entire stack; do not sort or remove sheets.
3. Flip the whole stack over once about the vertical/long edge and put it in the main paper tray.
4. Continue the job; the agent prints all back sides.

The same reload motion is used for long-edge and short-edge binding. The agent rotates the back pages in software; clients only choose the binding mode and press Continue. Virtual duplex currently accepts PDF only and one copy per job.

Configuration lives under `ieee-tamu.printing.virtualDuplex`:

- `frontOrder` / `backOrder` — page ordering for each pass
- `longEdgeBackRotation` / `shortEdgeBackRotation` — `0` or `180`
- `maxPages`, `reloadTimeoutSeconds`, `settleSeconds`
- `calibration` — allow per-request `frontOrder`, `backOrder`, and `backRotation` overrides for physical calibration

The agent pauses the physical queue while waiting for the reload so other jobs cannot print onto the reloaded stack. It rejects new print jobs while a manual duplex job is active.

See `calibration/README.md` for the physical calibration procedure and the
provided 4-page/5-page test documents.

Useful endpoints:

```bash
curl -s http://localhost:8788/duplex/config
curl -s -X POST 'http://localhost:8788/print?filename=test.pdf&duplex=long-edge' \
  -H 'Content-Type: application/pdf' --data-binary @test.pdf
curl -s -X POST http://localhost:8788/duplex/continue \
  -H 'Content-Type: application/json' -d '{"jobId":"duplex_..."}'
```

## 3D printing

`ieee-tamu-5B` runs a control API for the Bambu Lab X2D in the officer lounge at `192.168.1.66`. The Discord bot talks to it instead of speaking Bambu's LAN protocols directly:

```
/3dprint  ->  discord bot  ->  http://192.168.1.10:8789  ->  MQTT + FTPS  ->  X2D
/3dprint-status  ->  discord bot  ->  agent  ->  RTSPS snapshot + MQTT status
```

The module is `ieee-tamu.bambu-printer`; the service is `bambu-printer-agent.service`. It keeps a persistent MQTT/TLS connection to the printer's status feed and exposes:

- `GET /status` — state, progress, temperatures, fans, AMS/filament, errors, and camera availability
- `GET /snapshot` — one JPEG frame from the chamber camera (RTSPS on port 322)
- `GET /filaments` — AMS slots and the active tray
- `POST /print?filename=...&plate=1&start=false` — upload a pre-sliced `.gcode.3mf` over FTPS and return an `uploadId`, the sliced `filaments`, live AMS/external `slots`, `capabilities`, `printerState`, and the stored print options. No job is started and no mapping is guessed.
- `POST /start` — JSON `{ "uploadId": "...", "filament_map": [0, 3] }` starts the uploaded file. The array is one global tray id per sliced filament; `254`/`255` or `"ext"` selects an external spool. The agent validates the mapping against the live slots and returns `needsMapping` with the current filaments and slots if it is wrong.
- `POST /print?...&filament_map=1,3` — legacy upload-and-start in one request. It now requires an explicit mapping; `"auto"` or an omitted mapping is rejected.
- `dry_run=true` on `/print` inspects the parsed file without uploading or starting.
- Upload sessions expire after one hour. The submitted `.gcode.3mf` remains on the printer.
- `POST /stop`, `/pause`, `/resume` — job control

The printer's LAN access code is stored as the sops secret `bambu_x2d_access_code` and read by the `bambu-printer` service user. The MQTT connection uses `bblp` plus that code; FTPS uses implicit TLS on port 990 and reuses the control connection's TLS session; the camera uses the printer's RTSPS stream on port 322.

**Important:** newer X2D firmware rejects unsigned `print.*` MQTT commands unless Developer Mode is enabled. Status and the camera work without it, but `/3dprint` (and pause/stop) will return `mqtt message verify failed`. On the printer, enable **Settings → LAN Only** and **Developer Mode**. LAN-only mode disconnects the printer from Bambu Cloud while it is active. The agent reports `developerMode` and `capabilities.startPrint` in `/status` so the bot can warn users.

Useful commands on the host:

```bash
systemctl status bambu-printer-agent
journalctl -u bambu-printer-agent -f
curl -s http://localhost:8789/health
curl -s http://localhost:8789/status
curl -s http://localhost:8789/snapshot -o /tmp/bed.jpg
curl -s http://localhost:8789/filaments
```

The control API is unauthenticated unless `ieee-tamu.bambu-printer.tokenFile` is set (for example to a sops-nix secret containing a bearer token). Keep port 8789 on the trusted campus LAN. To enable auth, add a sops secret on the node, point `ieee-tamu.bambu-printer.tokenFile` at `config.sops.secrets.<name>.path`, and set the same value as `BAMBU_AGENT_TOKEN` in `cluster-infra/secrets/discord.yaml`.

## Wi-Fi for IoT devices

`ieee-tamu-5B` also runs a 2.4 GHz WPA2 access point for devices that cannot use the campus WPA-Enterprise network. The wired `enp1s0` and wireless `wlp0s12f0` interfaces are bridged into `br0`, so wireless clients get a normal IEEE LAN address (DHCP from the LAN router) rather than being NATed. The host's cluster IP and keepalived VIP both live on `br0`.

The network is named `IEEE TAMU Lounge` and is hidden. Its WPA2 passphrase is managed through the cluster secrets.

Hidden SSIDs are not a security control. Bambu's setup app scans for broadcast networks, so P1/A1 printers should be joined to this hidden network with a `user_wifi.cfg` on the root of the microSD card:

```
ssid: IEEE TAMU Lounge
password: <the configured WPA2 passphrase>
```

Insert the card and restart the printer. The passphrase is alphanumeric only, so it also works with the on-screen keyboard if the network is temporarily unhidden (`ieee-tamu.wifi-ap.hidden = false`). The module is `ieee-tamu.wifi-ap`; useful commands on the host:

```bash
systemctl status hostapd
journalctl -u hostapd -f
bridge link
iw dev wlp0s12f0 info
hostapd_cli status
```

Because the host IP moves from `enp1s0` to `br0`, the first deploy will briefly drop the SSH connection. Reconnect to `192.168.1.10`; the address is unchanged.

# Modules

This directory contains the NixOS and flake-parts modules used by the cluster. Custom config options use the `config.ieee-tamu` namespace.

## Modules

- `wyse.nix` — Main hardware-specific module for Dell Wyse thin clients (imports all sub-modules).
- `cluster-node.nix` — k3s cluster node configuration with role, init, and firewall rules.
- `ha-vip.nix` — Keepalived-based high-availability virtual IP for the k3s API.
- `network-map.nix` — Cluster hostname-to-IP mapping for `/etc/hosts` and interface config.
- `lounge-music.nix` — Headless mpv/yt-dlp player plus an HTTP control API for the officer lounge speakers.
- `printing.nix` — CUPS printer plus an HTTP control API for the officer lounge printer, including manual whole-stack virtual duplex.
- `bambu-printer.nix` — HTTP control API for the officer lounge Bambu Lab X2D (MQTT status, FTPS uploads, RTSPS camera snapshots).
- `wifi-ap.nix` — Bridged 2.4 GHz WPA2 access point for IoT devices, used by the Bambu printer.
- `wireguard.nix` — WireGuard road-warrior server for remote access to the IEEE LAN.
- `ci.nix` — CI/CD support via nix-github-actions for GitHub Actions.
- `minimal.nix` — Minimal NixOS profile (headless, minimal kernel modules).
- `meta.nix` — Metadata options (owner, flake URL).

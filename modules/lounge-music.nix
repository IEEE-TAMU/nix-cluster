{
  flake.modules.nixos.lounge-music =
    {
      config,
      lib,
      pkgs,
      ...
    }:
    let
      cfg = config.ieee-tamu.lounge-music;
      runtimeDirectory = "lounge-music";
      mpvSocket = "/run/${runtimeDirectory}/mpv.sock";
      agentScript = ./lounge-music-agent.py;
      servicePath = [
        pkgs.mpv
        pkgs.yt-dlp
        pkgs.deno
        pkgs.python3
        pkgs.alsa-utils
      ];
      ytdlRawOptions = [
        "yes-playlist="
        "playlist-end=${toString cfg.maxQueueLength}"
        # YouTube's default TVHTML5 URLs return 403 for some videos; visionos works.
        "extractor-args=youtube:player_client=visionos"
      ]
      ++ lib.optional (cfg.ytdlpCookiesFile != null) "cookies=${toString cfg.ytdlpCookiesFile}";
      mpvArgs = [
        "--idle=yes"
        "--no-video"
        "--audio-display=no"
        "--no-config"
        "--terminal=no"
        "--volume=${toString cfg.maxVolume}"
        "--ytdl-format=bestaudio/best"
        "--input-ipc-server=${mpvSocket}"
      ]
      ++ lib.optional (cfg.audioDevice != null) "--audio-device=${cfg.audioDevice}"
      ++ lib.optional (cfg.audioFilter != null) "--af=${cfg.audioFilter}"
      ++ [
        "--ytdl-raw-options=${lib.concatStringsSep "," ytdlRawOptions}"
      ]
      ++ cfg.extraMpvArgs;
      sonobusSettings = pkgs.writeText "lounge-sonobus.settings" (
        lib.replaceStrings [ "@PORT@" ] [ (toString cfg.sonobus.port) ] (
          builtins.readFile ./lounge-sonobus.settings
        )
      );
      sonobusServer =
        if cfg.sonobus.server != null then
          cfg.sonobus.server
        else if cfg.sonobus.localServer.enable then
          "${cfg.sonobus.localServer.publicHost}:${toString cfg.sonobus.localServer.port}"
        else
          "aoo.sonobus.net:10998";
      sonobusLauncher = pkgs.writeShellScript "lounge-sonobus" ''
        set -eu
        args=(
          -q
          -g ${lib.escapeShellArg cfg.sonobus.group}
          -n ${lib.escapeShellArg cfg.sonobus.username}
          -c ${lib.escapeShellArg sonobusServer}
          -l ${lib.escapeShellArg (toString sonobusSettings)}
        )
        ${lib.optionalString (cfg.sonobus.groupPassword != null) ''
          args+=(-p ${lib.escapeShellArg cfg.sonobus.groupPassword})
        ''}
        ${lib.optionalString (cfg.sonobus.groupPasswordFile != null) ''
          if [ ! -r ${lib.escapeShellArg (toString cfg.sonobus.groupPasswordFile)} ]; then
            echo "lounge-sonobus: cannot read group password file" >&2
            exit 1
          fi
          args+=(-p "$(cat ${lib.escapeShellArg (toString cfg.sonobus.groupPasswordFile)})")
        ''}
        ${lib.concatStringsSep "\n" (map (arg: "args+=(${lib.escapeShellArg arg})") cfg.sonobus.extraArgs)}
        exec ${pkgs.sonobus}/bin/sonobus "''${args[@]}"
      '';
      activityScript = ./lounge-sonobus-activity.py;
      aooserver = pkgs.callPackage ../pkgs/aooserver.nix { };
    in
    {
      options.ieee-tamu.lounge-music = {
        enable = lib.mkEnableOption "the lounge music player and control API";

        port = lib.mkOption {
          type = lib.types.port;
          default = 8787;
          description = "TCP port for the lounge music control API.";
        };

        bindAddress = lib.mkOption {
          type = lib.types.str;
          default = "0.0.0.0";
          description = "Address the control API binds to.";
        };

        openFirewall = lib.mkOption {
          type = lib.types.bool;
          default = true;
          description = "Open the control API port in the host firewall.";
        };

        audioDevice = lib.mkOption {
          type = lib.types.nullOr lib.types.str;
          default = null;
          example = "alsa/hw:CARD=PCH,DEV=0";
          description = ''
            mpv audio device. Leave null to use mpv's default device.
            Run `mpv --audio-device=help` on the host to list the available devices.
          '';
        };

        tokenFile = lib.mkOption {
          type = lib.types.nullOr lib.types.path;
          default = null;
          description = ''
            File containing a bearer token required by the control API.
            When null the API is unauthenticated and should only be reachable
            from a trusted network.
          '';
        };

        ytdlpCookiesFile = lib.mkOption {
          type = lib.types.nullOr lib.types.path;
          default = null;
          description = ''
            Optional Netscape-format cookies file passed to yt-dlp. Useful when
            YouTube asks for sign-in or bot verification.
          '';
        };

        maxQueueLength = lib.mkOption {
          type = lib.types.ints.positive;
          default = 25;
          description = "Maximum number of queued tracks.";
        };

        maxVolume = lib.mkOption {
          type = lib.types.ints.between 0 100;
          default = 100;
          description = ''
            Maximum software volume the control API will set (0-100). mpv also
            starts at this level.
          '';
        };

        audioFilter = lib.mkOption {
          type = lib.types.nullOr lib.types.str;
          default = "lavfi=[dynaudnorm=f=500:g=31]";
          description = ''
            mpv audio filter chain. The default uses ffmpeg's dynaudnorm to
            even out loudness between tracks. Set to null to disable.
          '';
        };

        maximizeAlsaMixer = lib.mkOption {
          type = lib.types.bool;
          default = true;
          description = ''
            Best-effort `amixer` calls that unmute and set common ALSA controls
            (Master, PCM, Headphone, Speaker) to 100% when the player starts.
            Missing controls are ignored. Use the physical speaker knob for
            loudness.
          '';
        };

        extraMpvArgs = lib.mkOption {
          type = lib.types.listOf lib.types.str;
          default = [ ];
          description = "Extra arguments appended to the mpv command line.";
        };

        sonobus = {
          enable = lib.mkEnableOption "the SonoBus receiver for laptop audio";

          group = lib.mkOption {
            type = lib.types.str;
            default = "ieee-tamu-lounge";
            description = "SonoBus group name.";
          };

          username = lib.mkOption {
            type = lib.types.str;
            default = "lounge-speakers";
            description = "SonoBus username shown to other group members.";
          };

          groupPassword = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = null;
            description = "SonoBus group password. Prefer groupPasswordFile.";
          };

          groupPasswordFile = lib.mkOption {
            type = lib.types.nullOr lib.types.path;
            default = null;
            description = "File containing the SonoBus group password.";
          };

          server = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = null;
            description = ''
              SonoBus connection server, as host or host:port. When null, the
              local server (if enabled) or the public server is used.
            '';
          };

          localServer = {
            enable = lib.mkOption {
              type = lib.types.bool;
              default = false;
              description = ''
                Run a local AOO connection server for SonoBus instead of using
                the public server. This is only needed when the public server is
                unreachable.
              '';
            };

            port = lib.mkOption {
              type = lib.types.port;
              default = 10998;
              description = "TCP and UDP port for the local AOO server.";
            };

            publicHost = lib.mkOption {
              type = lib.types.str;
              default = "ieee-tamu.engr.tamu.edu";
              description = ''
                Host/IP peers use to reach the local server. The server uses
                the address peers connect from when introducing them, so the
                receiver should use the same public address as remote clients.
              '';
            };

            aliases = lib.mkOption {
              type = lib.types.attrsOf lib.types.str;
              default = { };
              description = ''
                Map of SonoBus usernames to the public host:port that the
                server should advertise to peers. Useful when NAT reflection
                makes a client appear with the wrong source address.
              '';
            };

            openFirewall = lib.mkOption {
              type = lib.types.bool;
              default = true;
              description = "Open the local AOO server TCP and UDP ports.";
            };
          };

          port = lib.mkOption {
            type = lib.types.port;
            default = 43210;
            description = "UDP port used for incoming SonoBus audio.";
          };

          openFirewall = lib.mkOption {
            type = lib.types.bool;
            default = true;
            description = "Open the SonoBus UDP port in the host firewall.";
          };

          activityFile = lib.mkOption {
            type = lib.types.str;
            default = "/run/lounge-sonobus/activity.json";
            description = "JSON file written by the activity monitor for the music agent.";
          };

          activityThreshold = lib.mkOption {
            type = lib.types.ints.positive;
            default = 4096;
            description = "Inbound bytes per second required to consider the stream active.";
          };

          activityIdleTimeout = lib.mkOption {
            type = lib.types.ints.positive;
            default = 5;
            description = "Seconds without inbound audio before the stream is considered stopped.";
          };

          pauseMusic = lib.mkOption {
            type = lib.types.bool;
            default = true;
            description = "Pause mpv while a SonoBus stream is active.";
          };

          resumeDelay = lib.mkOption {
            type = lib.types.ints.unsigned;
            default = 10;
            description = ''
              Seconds to wait after a SonoBus stream ends before resuming mpv
              that was paused by the agent. Set to 0 to never resume
              automatically.
            '';
          };

          rejectPlayWhileActive = lib.mkOption {
            type = lib.types.bool;
            default = true;
            description = "Reject new /play requests while a SonoBus stream is active.";
          };

          extraArgs = lib.mkOption {
            type = lib.types.listOf lib.types.str;
            default = [ ];
            description = "Extra arguments appended to the SonoBus command line.";
          };

          dmix = {
            enable = lib.mkOption {
              type = lib.types.bool;
              default = true;
              description = ''
                Configure ALSA dmix so SonoBus and mpv can share the speakers
                without one of them failing to open the device.
              '';
            };
          };
        };
      };

      config = lib.mkIf cfg.enable {
        users.groups.lounge-music = { };

        users.users.lounge-music = {
          isSystemUser = true;
          group = "lounge-music";
          extraGroups = [ "audio" ];
          home = "/var/lib/lounge-music";
        };

        environment.systemPackages = with pkgs; [
          alsa-utils
          mpv
          yt-dlp
        ];

        networking.firewall.allowedTCPPorts =
          lib.optionals cfg.openFirewall [ cfg.port ]
          ++ lib.optionals (
            cfg.sonobus.enable && cfg.sonobus.localServer.enable && cfg.sonobus.localServer.openFirewall
          ) [ cfg.sonobus.localServer.port ];

        networking.firewall.allowedUDPPorts =
          lib.optionals (cfg.sonobus.enable && cfg.sonobus.openFirewall) [ cfg.sonobus.port ]
          ++ lib.optionals (
            cfg.sonobus.enable && cfg.sonobus.localServer.enable && cfg.sonobus.localServer.openFirewall
          ) [ cfg.sonobus.localServer.port ];

        # Count inbound SonoBus packets before the Kubernetes rules so the
        # activity monitor sees them. This only runs when the port is already
        # allowed; the explicit ACCEPT rule is what makes the counter visible.
        networking.firewall.extraCommands =
          lib.mkIf (cfg.sonobus.enable && cfg.sonobus.openFirewall && config.networking.firewall.enable)
            ''
              ${pkgs.iptables}/bin/iptables -w -C INPUT -p udp \
                --dport ${toString cfg.sonobus.port} \
                -m comment --comment "lounge-sonobus-activity" -j ACCEPT 2>/dev/null ||
              ${pkgs.iptables}/bin/iptables -w -I INPUT 1 -p udp \
                --dport ${toString cfg.sonobus.port} \
                -m comment --comment "lounge-sonobus-activity" -j ACCEPT
            '';

        assertions = [
          {
            assertion = !(cfg.sonobus.groupPassword != null && cfg.sonobus.groupPasswordFile != null);
            message = "ieee-tamu.lounge-music.sonobus: set groupPassword or groupPasswordFile, not both.";
          }
        ];

        # ALSA dmix lets mpv and SonoBus share the analog output. Without this,
        # whichever process opens the card first keeps it exclusively.
        environment.etc."asound.conf" = lib.mkIf cfg.sonobus.dmix.enable {
          text = ''
            pcm.loungedmix {
                type dmix
                ipc_key 1024
                ipc_perm 0660
                slave {
                    pcm "hw:0,0"
                    rate 48000
                    format S16_LE
                    channels 2
                    period_size 512
                    buffer_size 2048
                }
            }

            pcm.!default {
                type plug
                slave.pcm "loungedmix"
            }
          '';
        };

        systemd.services.lounge-sonobus-server =
          lib.mkIf (cfg.sonobus.enable && cfg.sonobus.localServer.enable)
            {
              description = "AOO connection server for lounge SonoBus";
              wantedBy = [ "multi-user.target" ];
              after = [ "network.target" ];
              environment = lib.optionalAttrs (cfg.sonobus.localServer.aliases != { }) {
                AOO_ALIASES = lib.concatStringsSep "," (
                  lib.mapAttrsToList (name: address: "${name}=${address}") (cfg.sonobus.localServer.aliases)
                );
              };
              serviceConfig = {
                Type = "simple";
                User = "lounge-music";
                Group = "lounge-music";
                ExecStart = "${aooserver}/bin/aooserver -p ${toString cfg.sonobus.localServer.port}";
                Restart = "always";
                RestartSec = 5;
                NoNewPrivileges = true;
                PrivateTmp = true;
                ProtectSystem = "strict";
                ProtectHome = true;
                RestrictAddressFamilies = [
                  "AF_UNIX"
                  "AF_INET"
                  "AF_INET6"
                  "AF_NETLINK"
                ];
              };
            };

        systemd.services.lounge-sonobus = lib.mkIf cfg.sonobus.enable {
          description = "SonoBus receiver for lounge laptop audio";
          wantedBy = [ "multi-user.target" ];
          after = [
            "network-online.target"
            "sound.target"
            "lounge-music-mpv.service"
          ]
          ++ lib.optional cfg.sonobus.localServer.enable "lounge-sonobus-server.service"
          ++ lib.optional (cfg.sonobus.groupPasswordFile != null) "sops-install-secrets.service";
          wants = [
            "network-online.target"
          ]
          ++ lib.optional cfg.sonobus.localServer.enable "lounge-sonobus-server.service";
          requires = lib.optional cfg.sonobus.localServer.enable "lounge-sonobus-server.service";
          environment = {
            HOME = "/var/lib/lounge-sonobus";
            XDG_CONFIG_HOME = "/var/lib/lounge-sonobus/.config";
            XDG_CACHE_HOME = "/var/cache/lounge-sonobus";
          };
          serviceConfig = {
            Type = "simple";
            User = "lounge-music";
            Group = "lounge-music";
            SupplementaryGroups = [ "audio" ];
            StateDirectory = "lounge-sonobus";
            CacheDirectory = "lounge-sonobus";
            ExecStart = sonobusLauncher;
            Restart = "always";
            RestartSec = 5;
            NoNewPrivileges = true;
            PrivateTmp = true;
            ProtectSystem = "strict";
            ProtectHome = true;
            RestrictAddressFamilies = [
              "AF_UNIX"
              "AF_INET"
              "AF_INET6"
              "AF_NETLINK"
            ];
          };
        };

        systemd.services.lounge-sonobus-activity = lib.mkIf cfg.sonobus.enable {
          description = "SonoBus activity monitor for the lounge music agent";
          wantedBy = [ "multi-user.target" ];
          after = [
            "firewall.service"
            "lounge-music-agent.service"
          ];
          environment = {
            SONOBUS_PORT = toString cfg.sonobus.port;
            SONOBUS_ACTIVITY_FILE = cfg.sonobus.activityFile;
            SONOBUS_ACTIVITY_THRESHOLD = toString cfg.sonobus.activityThreshold;
            SONOBUS_ACTIVITY_IDLE = toString cfg.sonobus.activityIdleTimeout;
            IPTABLES = "${pkgs.iptables}/bin/iptables";
          };
          serviceConfig = {
            Type = "simple";
            User = "root";
            RuntimeDirectory = "lounge-sonobus";
            ExecStart = "${pkgs.python3}/bin/python3 ${activityScript}";
            Restart = "always";
            RestartSec = 5;
            NoNewPrivileges = true;
            PrivateTmp = true;
            ProtectSystem = "full";
            ProtectHome = true;
            RestrictAddressFamilies = [
              "AF_UNIX"
              "AF_NETLINK"
              "AF_INET"
              "AF_INET6"
            ];
          };
        };

        systemd.services.lounge-music-mpv = {
          description = "Lounge music player (mpv)";
          wantedBy = [ "multi-user.target" ];
          after = [
            "network.target"
            "sound.target"
          ];
          path = servicePath;
          environment = {
            HOME = "/var/lib/lounge-music";
            XDG_CACHE_HOME = "/var/cache/lounge-music";
          };
          serviceConfig = {
            Type = "simple";
            User = "lounge-music";
            Group = "lounge-music";
            SupplementaryGroups = [ "audio" ];
            RuntimeDirectory = runtimeDirectory;
            StateDirectory = runtimeDirectory;
            CacheDirectory = runtimeDirectory;
            Restart = "always";
            RestartSec = 2;
            ExecStart = "${pkgs.mpv}/bin/mpv ${lib.escapeShellArgs mpvArgs}";
            ExecStartPre = lib.optionals cfg.maximizeAlsaMixer (
              map (control: "-${pkgs.alsa-utils}/bin/amixer -q sset ${control} 100% unmute") [
                "Master"
                "PCM"
                "Headphone"
                "Speaker"
              ]
            );
            NoNewPrivileges = true;
            PrivateTmp = true;
            ProtectSystem = "strict";
            ProtectHome = true;
            RestrictAddressFamilies = [
              "AF_UNIX"
              "AF_INET"
              "AF_INET6"
              "AF_NETLINK"
            ];
          };
        };

        systemd.services.lounge-music-agent = {
          description = "Lounge music control API";
          wantedBy = [ "multi-user.target" ];
          after = [
            "lounge-music-mpv.service"
          ]
          ++ lib.optional (cfg.tokenFile != null) "sops-install-secrets.service";
          requires = [ "lounge-music-mpv.service" ];
          path = servicePath;
          environment = {
            BIND_ADDRESS = cfg.bindAddress;
            MAX_QUEUE_LENGTH = toString cfg.maxQueueLength;
            MAX_VOLUME = toString cfg.maxVolume;
            MPV_SOCKET = mpvSocket;
            PORT = toString cfg.port;
            SONOBUS_ACTIVITY_FILE = cfg.sonobus.activityFile;
            SONOBUS_PAUSE_ON_ACTIVE = if cfg.sonobus.pauseMusic then "1" else "0";
            SONOBUS_RESUME_DELAY = toString cfg.sonobus.resumeDelay;
            SONOBUS_REJECT_PLAY = if cfg.sonobus.rejectPlayWhileActive then "1" else "0";
          }
          // lib.optionalAttrs (cfg.tokenFile != null) {
            TOKEN_FILE = toString cfg.tokenFile;
          };
          serviceConfig = {
            Type = "simple";
            User = "lounge-music";
            Group = "lounge-music";
            Restart = "always";
            RestartSec = 2;
            ExecStart = "${pkgs.python3}/bin/python3 ${agentScript}";
            NoNewPrivileges = true;
            PrivateTmp = true;
            ProtectSystem = "strict";
            ProtectHome = true;
            RestrictAddressFamilies = [
              "AF_UNIX"
              "AF_INET"
              "AF_INET6"
              "AF_NETLINK"
            ];
          };
        };
      };
    };
}

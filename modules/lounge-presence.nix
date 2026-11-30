{
  flake.modules.nixos.lounge-presence =
    {
      config,
      lib,
      pkgs,
      ...
    }:
    let
      cfg = config.ieee-tamu.lounge-presence;
      bridgeScript = ./lounge-presence-serial.py;
      python = pkgs.python3.withPackages (ps: [ ps.pyserial ]);
    in
    {
      options.ieee-tamu.lounge-presence = {
        enable = lib.mkEnableOption "the lounge light sensor serial bridge";

        device = lib.mkOption {
          type = lib.types.str;
          default = "/dev/lounge-presence";
          description = "Serial device exposed by the udev rule.";
        };

        usbPath = lib.mkOption {
          type = lib.types.str;
          default = "pci-0000:00:15.0-usb-0:1.3:1.0";
          description = ''
            udev ID_PATH of the ESP32's USB-serial adapter. Pinning the physical
            port prevents another CP2102 from being mistaken for the sensor.
          '';
        };

        baudRate = lib.mkOption {
          type = lib.types.ints.positive;
          default = 115200;
          description = "Serial baud rate used by the ESP32 firmware.";
        };

        botUrl = lib.mkOption {
          type = lib.types.str;
          default = "http://192.168.1.10/officer-status";
          description = "Discord bot officer-status endpoint.";
        };

        deviceId = lib.mkOption {
          type = lib.types.str;
          default = "esp32-lounge-light-1";
          description = "Device ID sent to the bot.";
        };

        tokenFile = lib.mkOption {
          type = lib.types.nullOr lib.types.path;
          default = null;
          description = ''
            File containing the bearer token for the bot. Point this at a
            sops-nix secret. When null, no Authorization header is sent.
          '';
        };
      };

      config = lib.mkIf cfg.enable {
        users.groups.lounge-presence = { };

        users.users.lounge-presence = {
          isSystemUser = true;
          group = "lounge-presence";
        };

        services.udev.extraRules = ''
          SUBSYSTEM=="tty", ENV{ID_PATH}=="${cfg.usbPath}", SYMLINK+="lounge-presence", GROUP="lounge-presence", MODE="0660"
        '';

        systemd.services.lounge-presence = {
          description = "Lounge officer presence serial bridge";
          wantedBy = [ "multi-user.target" ];
          after = [
            "network-online.target"
          ]
          ++ lib.optional (cfg.tokenFile != null) "sops-install-secrets.service";
          wants = [ "network-online.target" ];
          environment = {
            BAUD_RATE = toString cfg.baudRate;
            BOT_URL = cfg.botUrl;
            DEVICE_ID = cfg.deviceId;
            PYTHONDONTWRITEBYTECODE = "1";
            SERIAL_DEVICE = cfg.device;
          }
          // lib.optionalAttrs (cfg.tokenFile != null) {
            TOKEN_FILE = toString cfg.tokenFile;
          };
          serviceConfig = {
            Type = "simple";
            User = "lounge-presence";
            Group = "lounge-presence";
            Restart = "always";
            RestartSec = 5;
            ExecStart = "${python}/bin/python3 ${bridgeScript}";
            NoNewPrivileges = true;
            PrivateTmp = true;
            ProtectSystem = "strict";
            ProtectHome = true;
            RestrictAddressFamilies = [
              "AF_UNIX"
              "AF_INET"
              "AF_INET6"
            ];
          };
        };
      };
    };
}

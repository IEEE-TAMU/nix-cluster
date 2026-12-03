{
  flake.modules.nixos.printing =
    {
      config,
      lib,
      pkgs,
      ...
    }:
    let
      cfg = config.ieee-tamu.printing;
      agentScript = ./print-agent.py;
      servicePath = [
        pkgs.cups
        pkgs.coreutils
        pkgs.ghostscript
        pkgs.python3
        pkgs.qpdf
      ];
    in
    {
      options.ieee-tamu.printing = {
        enable = lib.mkEnableOption "the CUPS printer and print control API";

        printerName = lib.mkOption {
          type = lib.types.str;
          default = "Brother_MFC-7360N";
          description = "CUPS queue name.";
        };

        deviceUri = lib.mkOption {
          type = lib.types.str;
          default = "lpd://192.168.1.38/binary_p1";
          description = "CUPS device URI for the printer.";
        };

        model = lib.mkOption {
          type = lib.types.str;
          default = "brother-BrGenML1-cups-en.ppd";
          description = "PPD model name passed to lpadmin.";
        };

        location = lib.mkOption {
          type = lib.types.str;
          default = "IEEE Lounge";
          description = "Human-readable printer location.";
        };

        ppdOptions = lib.mkOption {
          type = lib.types.attrsOf lib.types.str;
          default = {
            PageSize = "Letter";
          };
          description = "Default PPD options for the printer.";
        };

        drivers = lib.mkOption {
          type = lib.types.listOf lib.types.package;
          default = [ pkgs.brgenml1cupswrapper ];
          description = "CUPS driver packages for the printer.";
        };

        port = lib.mkOption {
          type = lib.types.port;
          default = 8788;
          description = "TCP port for the print control API.";
        };

        bindAddress = lib.mkOption {
          type = lib.types.str;
          default = "0.0.0.0";
          description = "Address the print control API binds to.";
        };

        openFirewall = lib.mkOption {
          type = lib.types.bool;
          default = true;
          description = "Open the print control API port in the host firewall.";
        };

        tokenFile = lib.mkOption {
          type = lib.types.nullOr lib.types.path;
          default = null;
          description = ''
            File containing a bearer token required by the print control API.
            When null the API is unauthenticated and should only be reachable
            from a trusted network.
          '';
        };

        maxFileBytes = lib.mkOption {
          type = lib.types.ints.positive;
          default = 10 * 1024 * 1024;
          description = "Maximum upload size accepted by the print control API.";
        };

        maxCopies = lib.mkOption {
          type = lib.types.ints.positive;
          default = 20;
          description = "Maximum number of copies accepted per request.";
        };

        defaultLpOptions = lib.mkOption {
          type = lib.types.listOf lib.types.str;
          default = [ "media=Letter" ];
          description = "Default `lp -o` options applied to every job.";
        };

        virtualDuplex = {
          enable = lib.mkOption {
            type = lib.types.bool;
            default = true;
            description = "Enable manual whole-stack virtual duplex.";
          };

          frontOrder = lib.mkOption {
            type = lib.types.enum [
              "ascending"
              "descending"
            ];
            default = "descending";
            description = "Order of the front-side pages.";
          };

          backOrder = lib.mkOption {
            type = lib.types.enum [
              "ascending"
              "descending"
            ];
            default = "descending";
            description = "Order of the back-side pages.";
          };

          longEdgeBackRotation = lib.mkOption {
            type = lib.types.enum [
              0
              180
            ];
            default = 0;
            description = "Back-page rotation for long-edge binding.";
          };

          shortEdgeBackRotation = lib.mkOption {
            type = lib.types.enum [
              0
              180
            ];
            default = 180;
            description = "Back-page rotation for short-edge binding.";
          };

          maxPages = lib.mkOption {
            type = lib.types.ints.positive;
            default = 200;
            description = "Maximum number of pages accepted for virtual duplex.";
          };

          reloadTimeoutSeconds = lib.mkOption {
            type = lib.types.ints.positive;
            default = 900;
            description = "How long a duplex job waits for the manual reload.";
          };

          settleSeconds = lib.mkOption {
            type = lib.types.ints.unsigned;
            default = 10;
            description = "Delay after the front pass before prompting for reload.";
          };

          reloadInstructions = lib.mkOption {
            type = lib.types.str;
            default = "Wait until the printed stack stops moving, then take the entire stack out of the output tray. Do not sort, fan, or remove sheets. Flip the whole stack over once about the vertical/long edge, like turning a page, and place it in the main paper tray. Then press Continue.";
            description = "Instructions shown while waiting for the manual reload.";
          };

          calibration = lib.mkOption {
            type = lib.types.bool;
            default = false;
            description = "Allow per-request ordering and rotation overrides for calibration.";
          };
        };
      };

      config = lib.mkIf cfg.enable {
        services.printing = {
          enable = true;
          inherit (cfg) drivers;
        };

        # CUPS D-Bus calls to fprintd cause 30 second hangs in the web UI.
        security.pam.services.cups.fprintAuth = false;

        hardware.printers = {
          ensureDefaultPrinter = cfg.printerName;
          ensurePrinters = [
            {
              name = cfg.printerName;
              inherit (cfg)
                deviceUri
                location
                model
                ppdOptions
                ;
            }
          ];
        };

        networking.firewall.allowedTCPPorts = lib.optionals cfg.openFirewall [ cfg.port ];

        users.groups.print-agent = { };

        users.users.print-agent = {
          isSystemUser = true;
          group = "print-agent";
          extraGroups = [
            "lp"
            "lpadmin"
          ];
          home = "/var/lib/print-agent";
        };

        systemd.services.print-agent = {
          description = "Printer control API";
          wantedBy = [ "multi-user.target" ];
          after = [ "cups.socket" ] ++ lib.optional (cfg.tokenFile != null) "sops-install-secrets.service";
          wants = [ "cups.socket" ];
          path = servicePath;
          environment = {
            BIND_ADDRESS = cfg.bindAddress;
            DEFAULT_LP_OPTIONS = lib.concatStringsSep "," cfg.defaultLpOptions;
            DUPLEX_BACK_ORDER = cfg.virtualDuplex.backOrder;
            DUPLEX_CALIBRATION = if cfg.virtualDuplex.calibration then "1" else "0";
            DUPLEX_ENABLED = if cfg.virtualDuplex.enable then "1" else "0";
            DUPLEX_FRONT_ORDER = cfg.virtualDuplex.frontOrder;
            DUPLEX_LONG_EDGE_ROTATION = toString cfg.virtualDuplex.longEdgeBackRotation;
            DUPLEX_MAX_PAGES = toString cfg.virtualDuplex.maxPages;
            DUPLEX_RELOAD_INSTRUCTIONS = cfg.virtualDuplex.reloadInstructions;
            DUPLEX_RELOAD_TIMEOUT_SECONDS = toString cfg.virtualDuplex.reloadTimeoutSeconds;
            DUPLEX_SETTLE_SECONDS = toString cfg.virtualDuplex.settleSeconds;
            DUPLEX_SHORT_EDGE_ROTATION = toString cfg.virtualDuplex.shortEdgeBackRotation;
            DUPLEX_STATE_DIR = "/var/lib/print-agent/duplex";
            HOME = "/var/lib/print-agent";
            MAX_COPIES = toString cfg.maxCopies;
            MAX_FILE_BYTES = toString cfg.maxFileBytes;
            PORT = toString cfg.port;
            PRINTER_NAME = cfg.printerName;
          }
          // lib.optionalAttrs (cfg.tokenFile != null) {
            TOKEN_FILE = toString cfg.tokenFile;
          };
          serviceConfig = {
            Type = "simple";
            User = "print-agent";
            Group = "print-agent";
            SupplementaryGroups = [
              "lp"
              "lpadmin"
            ];
            StateDirectory = "print-agent";
            RuntimeDirectory = "print-agent";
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

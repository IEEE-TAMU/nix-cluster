{ self, inputs, ... }:
{
  ieee-tamu.network-map.hosts.ieee-tamu-5B = "192.168.1.10";

  flake.ci.x86_64-linux.nixos = [ "ieee-tamu-5B" ];

  flake.nixosConfigurations.ieee-tamu-5B = inputs.nixpkgs.lib.nixosSystem {
    modules = [
      self.modules.nixos.wyse
      self.modules.nixos.printing
      self.modules.nixos.bambu-printer
      self.modules.nixos.lounge-presence
      self.modules.nixos.wifi-ap
      (
        { config, ... }:
        {
          networking.hostName = "ieee-tamu-5B";

          # enp1s0 and the Wi-Fi AP are bridged into the IEEE LAN.
          ieee-tamu.network-map.interface = "br0";
          ieee-tamu.ha-vip.interface = "br0";

          sops.secrets.wifi_ap_password = { };
          sops.secrets.bambu_x2d_access_code = {
            owner = "bambu-printer";
          };
          sops.secrets.officer_status_api_key = {
            owner = "lounge-presence";
          };
          ieee-tamu.wifi-ap = {
            enable = true;
            ssid = "IEEE TAMU Lounge";
            # Channel 6 is shared with nearby campus APs and printer SSIDs.
            # Channel 11 tested clean (0% loss vs 3.5-4% on channel 6).
            channel = 11;
            # hidden = true;
            passwordFile = config.sops.secrets.wifi_ap_password.path;
          };

          ieee-tamu.cluster = {
            enable = true;
            node = {
              role = "server";
              initial = true;
            };
          };

          # Speakers in the officer lounge are wired to this node.
          ieee-tamu.lounge-music = {
            enable = true;
            # If mpv picks HDMI instead of the analog jack, set this to the
            # analog output reported by `mpv --audio-device=help`, e.g.:
            # audioDevice = "alsa/hw:CARD=PCH,DEV=0";
          };

          # Brother MFC-7360N in the officer lounge is on the cluster LAN.
          ieee-tamu.printing = {
            enable = true;
            deviceUri = "lpd://192.168.1.38/binary_p1";
            virtualDuplex = {
              enable = true;
              frontOrder = "descending";
              backOrder = "descending";
              longEdgeBackRotation = 0;
              shortEdgeBackRotation = 180;
              calibration = false;
            };
          };

          # Bambu Lab X2D in the officer lounge.
          ieee-tamu.bambu-printer = {
            enable = true;
            accessCodeFile = config.sops.secrets.bambu_x2d_access_code.path;
          };

          # ESP32 light sensor connected by USB to this host.
          ieee-tamu.lounge-presence = {
            enable = true;
            usbPath = "pci-0000:00:15.0-usb-0:1.3:1.0";
            tokenFile = config.sops.secrets.officer_status_api_key.path;
          };
        }
      )
    ];
  };
}

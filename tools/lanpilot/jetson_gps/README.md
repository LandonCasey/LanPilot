# USB GPS on the Jetson

A u-blox USB receiver plugged into the Jetson gives the comma its position when the comma's own GPS can't hear the
satellites, which Jetlink's USB 3 cable can cause. Written for the Waveshare UBX-M9140.

**What uses it:** recorded drives, the map app, turn names and stop signs on the screen, and the satellite icon. If the
receiver, the Jetson or its connection drops out, the comma goes back to its own GPS after 2 seconds.

**What doesn't:** nothing here steers, brakes or sets a speed. Map speed limits and Slow for Curves: Map can, so they still
need the comma's own GPS to have a position.

**How it gets there:** two ways, and the comma uses whichever arrives first.

- **Wi-Fi.** The Jetson and the comma have to be on the same network in the car, such as a phone hotspot. Positions go only
  to the comma, and each one is checked with a key. They aren't encrypted beyond the Wi-Fi's own encryption.
- **Jetlink's USB cable**, with no Wi-Fi at all. This needs a Jetlink server that adds `/run/jetlink-extra/state.json` to its
  telemetry. No released Jetlink does yet. It works only while the Jetson is running the driving model, about 5 times a
  second. The first time, with the car parked, watch that the big model stays on as it does without the receiver.

## Set it up

1. Plug the receiver into any USB port on the Jetson.
2. On the Jetson:
   ```bash
   curl -fsSL https://raw.githubusercontent.com/LandonCasey/LanPilot/develop/tools/lanpilot/jetson_gps/install.sh | bash
   ```
3. On the comma over SSH, with the car off, run the command the installer printed. It ends in `usb_gps pair` and a key.
4. In **Settings > OSM**, set **GPS Receiver Distance** to how far the receiver sits behind the comma.
5. With both on the same Wi-Fi and the car off, run this on the comma. It checks Wi-Fi only: for the cable, start the car and
   look at the satellite icon.
   ```bash
   cd /data/openpilot && python -m openpilot.sunnypilot.lanpilot.usb_gps check
   ```

## If the check finds nothing

- `journalctl -u lanpilot-gps -n 20` on the Jetson says whether it sees the receiver, has a position and reached the comma.
- Some hotspots block the announcement the Jetson uses to find the comma. Put the comma's address in
  `/etc/lanpilot-gps/options`, such as `LANPILOT_GPS_OPTIONS=--comma 172.20.10.4`, then
  `sudo systemctl restart lanpilot-gps`.

To turn it off, use **Jetson GPS Receiver** in Settings > OSM. To remove it from the Jetson, run the install command with
`bash -s remove` in place of `bash`.

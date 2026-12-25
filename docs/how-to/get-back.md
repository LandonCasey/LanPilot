# Get back to a working version

Rehearsed on a computer with the comma's own start and update scripts, not on a comma. Park first, with the car off.

The comma updates itself: parked on Wi-Fi, it downloads whatever is new on its branch, and the next start installs
it. To stop that, turn on **Settings > Developer > Show Advanced Controls**, then **Settings > Software >
Disable Updates**.

## It starts, but drives worse

No laptop needed, but the comma needs internet.

1. **Settings > Software > Target Branch > SELECT**, open **Non-Prebuilt Branches**, pick `previous`.
2. Tap **DOWNLOAD** and wait. If it says **CHECK**, tap that first.
3. Tap **INSTALL**. The comma restarts and builds, which takes several minutes. Leave it plugged in.

`previous` is the last version that is known to have driven fine. It can be older than Family Mode, so check alpha
longitudinal in **Settings > Developer** before driving with family. It stays on `previous` until you pick `develop` again the same way.

## It won't start, or says "failed to build"

Restart it once. If that doesn't help, from a laptop on the same Wi-Fi:

```
ssh comma@<the comma's address>
bash /data/openpilot/tools/lanpilot/go_back.sh
```

That puts back the version from before the update, without a download, and turns updates off so the bad one doesn't
return. If it says that version is gone:

```
bash /data/openpilot/tools/lanpilot/install.sh previous
```

SSH works without openpilot running, as long as it was turned on before. Write down the address while things work:
**Settings > Network > Advanced**.

## Back to the software from before LanPilot

```
bash /data/openpilot/tools/lanpilot/restore.sh
```

It has no Family Mode, so check alpha longitudinal before driving with family. LanPilot's own settings come back when
you [install LanPilot](../../tools/lanpilot/install.sh) again.

## Nothing else works: factory reset

**This erases everything on the comma**, including drives that weren't uploaded and your parking spots.

1. Restart the comma and tap the screen repeatedly as soon as it lights up, until **System Reset** shows. Confirm.
2. Connect Wi-Fi, choose custom software, and enter `zoompilot/main`. LanPilot can't be entered there.
3. Turn SSH on, add your GitHub username, and run the install command at the top of
   [install.sh](../../tools/lanpilot/install.sh).
4. Put your settings back with `backup.py load`, below.

If the reset screen never shows, use [flash.comma.ai](https://flash.comma.ai) from a computer.

## Make a backup first

On the comma:

```
cd /data/openpilot && python tools/lanpilot/backup.py save
```

Then on your computer, with the file name it printed:

```
scp comma@<the comma's address>:/data/lanpilot_backups/<file> .
```

It holds your settings, parking spots, marks and the map app key, not your drives. Keep it private: it holds keys and
where you live. To put it back, copy it to the comma and run `backup.py load <file>`, then restart.

Marks in the map app live in Cloudflare, which can undo changes for 7 days, or 30 on a paid plan. For a copy, run
this in the map app's folder: `npx wrangler d1 export lanpilot-map --remote --output=lanpilot-map.sql`

## What survives

| | Pick `previous` | go_back.sh | restore.sh | Factory reset |
| --- | --- | --- | --- | --- |
| Normal settings, Wi-Fi, calibration | yes | yes | yes | no |
| Settings only newer versions have | no | no | back after reinstalling | no |
| Parking spots, map marks, map app key | yes | yes | yes | only from a backup |
| Recorded drives | yes | yes | yes | only what was uploaded |

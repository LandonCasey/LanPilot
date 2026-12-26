# LanPilot map

A private web app that shows the drives your comma recorded: where you went, how fast, which turns you took and which speed limits the car and the map reported. You can mark road speeds and turns on it.

The comma sends finished drives to the app, and reads back your marks:

- **Turns and stop signs** only show on its screen. They never steer, stop the car or change the set speed. With **Slow for My Turns** on, the car slows for a turn you signal for, the way you drove it on your recorded drives and no faster than its saved speed. **Tune** on a turn shows those speeds, and lets you set the speed at the turn and how many feet before it the car is down to it. A turn's **Chime** box, off, leaves only the message.
- **Speeds** count as the posted limit on that road, in place of OpenStreetMap's. Speed Limit on the comma decides what follows: a sign, a warning, or Assist. A wrong number becomes a wrong limit, so copy it from the sign.
  Tap the road wherever the sign changes to give each stretch its own limit. Tap a marked road and press **Edit** to move, add or remove its stretches later.
- **School zones** make speed assist ignore the school speed outside the hours you enter.

Speeds and school zones are read when the car starts, and Family Mode ignores them. Each needs its update on the comma.

## What you need

- A Cloudflare account (the free plans are enough for one car)
- [Node.js](https://nodejs.org) 22.19 or newer on your computer

## 1. Put the app on Cloudflare

In this folder:

```sh
npm install
npx wrangler login
npx wrangler d1 create lanpilot-map
```

Copy `wrangler.example.jsonc` to `wrangler.jsonc`, and paste in the `database_id` that the last command printed. Git ignores `wrangler.jsonc`, so your copy stays off GitHub. Then:

```sh
npm run deploy
```

It prints the app's address. Opening it now says "Not signed in". It stays that way until step 2 is done.

## 2. Turn on the sign-in

1. In the Cloudflare dashboard, open **Workers & Pages**, then **lanpilot-map**, then **Settings**, then **Domains & Routes**.
2. Next to the `workers.dev` address, choose **Enable Cloudflare Access**. Note the two values it shows: the `POLICY_AUD` tag and the `TEAM_DOMAIN` address (`https://<your team>.cloudflareaccess.com`).
3. Choose **Manage Cloudflare Access** and make sure the policy allows only your own email address.
4. Give the app both values:

```sh
npx wrangler secret put POLICY_AUD
npx wrangler secret put TEAM_DOMAIN
```

Open the address on your phone and sign in. An empty map means it worked.

## 3. Connect the comma

1. In Cloudflare's Zero Trust dashboard, create a **service token**. Copy its Client ID and Client Secret, because the secret is shown only once.
2. In the app's Access policies, add a second policy with the action **Service Auth** that includes that token.
3. Put LanPilot on the comma if it isn't there yet. With the car off, over SSH:

```sh
curl -fsSL https://raw.githubusercontent.com/LandonCasey/LanPilot/develop/tools/lanpilot/install.sh | bash
```

   The earlier software is kept, and `bash /data/openpilot/tools/lanpilot/restore.sh` puts it back.

4. Once it has restarted, over SSH again:

```sh
cd /data/openpilot
python -m openpilot.sunnypilot.lanpilot.setup_map_app
```

5. On the comma's screen, open **Settings**, then **OSM**, and turn on **Record Routes**.

The app's header shows when the comma last checked in, and the **Marks** tab whether it has your latest changes. On the comma, the **LANLINK** box in the sidebar and the **OSM** settings show the same from its side.

To see a drive while it is still going, also turn on **Send Routes During Drives**. The comma then sends the drive so far about once a minute, over Wi-Fi, a phone hotspot or mobile data. If you use a hotspot, set it as metered in the comma's network settings, so it isn't used for large uploads such as video.

Without that, after a drive, park within reach of an unmetered Wi-Fi network. The drive appears in the app a minute or two after the car is off.

If the comma is ever lost, delete the service token in Cloudflare. That cuts off its access at once. The token can send drives and read your saved marks, but not read drives.

## What is stored, and where

- **On the comma:** `/data/lanpilot/routes`, up to 300 drives or 200 MB, oldest deleted first. The app's address and token are in `/data/lanpilot/map_app.json`, and a copy of your marks is in `/data/lanpilot/marks.json`.
- **On your Cloudflare account:** the drives and your marks, in the `lanpilot-map` database.
- **OpenStreetMap's tile server** draws the background, so it can see which area you are looking at, but not your drives.

## Try it without Cloudflare

`node test/local.js` runs the app at `http://127.0.0.1:8788` on your computer, with an empty database that is gone when you stop it.

`npm test` runs the tests against Cloudflare's local runtime.

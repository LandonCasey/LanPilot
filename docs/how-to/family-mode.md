# Family mode

One switch for drives with other people in the car: **Settings > Toggles > Family Mode**. It works while
disengaged. Not yet tried in a car.

## What it turns off

| Feature | With family mode on |
| --- | --- |
| Alpha longitudinal | the car's own cruise, with its front radar left alone |
| Speed Limit: Assist, and Slow Without Asking | the limit is only shown |
| Slow for Curves, Custom ACC Speed Increments | off, so nothing presses the cruise buttons |
| Ask to Pass, Parking Guide | off |
| Saved turns and stop signs on the screen | hidden, no chime |
| Lane changes without a nudge | need a nudge |
| Lane Turn Desires, Lane Center Assist | off |

These settings are locked while it is on, and return to what they were when you turn it off. Steering, the driving
model, Jetlink, route recording and GPS stay as they are. Features that aren't in this table aren't touched.

## When the car needs a restart

Alpha longitudinal silences the front radar, and with it the factory collision warning and braking. Waking the radar
with the car on can leave a cruise error until the car is restarted. So if the car started with alpha longitudinal,
the rest turns off at once, but alpha longitudinal stays until you **park, turn the car off, and turn it on again**.
The screen says that the factory radar is still off until then.

The small **Family mode** sign on the driving screen means that the radar was not silenced on this drive, that the
car's cruise messages arrive, and that the car reports no cruise fault. It is not a test of the car's automatic braking:
the dash is still where the car shows a problem with that.

Turning family mode off during a drive brings everything back except alpha longitudinal, which returns the next time
the car starts.

The list of settings is `LIMITS` in `openpilot/sunnypilot/lanpilot/family_mode.py`. Add new experimental features there.

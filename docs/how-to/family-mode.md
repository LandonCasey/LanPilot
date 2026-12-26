# Family mode

One switch for drives with other people in the car: **Settings > Toggles > Family Mode**. It works while
disengaged. Not yet tried in a car.

## What it turns off

Family mode leaves what zoompilot and sunnypilot have, as you set it, and turns off what LanPilot added:

| Feature | With family mode on |
| --- | --- |
| Alpha longitudinal | the car's own cruise, with its front radar left alone |
| Slow Without Asking | off. Speed Limit: Assist works as in zoompilot, and asks |
| Slow for My Turns, Ask to Pass, Parking Guide, Game Controller Steering | off |
| Saved turns and stop signs on the screen | hidden, no chime |
| Speeds marked in the map app | not used |
| School zones from the map app | not used, so a school limit counts at all hours |
| Slow for Curves: Map | off only while Jetson GPS Receiver is on, as it would slow by that position |

Lane changes without a nudge, Slow for Curves: Vision, steering, the driving model and Jetlink stay on. Drives are
still recorded and sent, and the Jetson's GPS receiver keeps working for them.

The settings it turns off are locked while it is on, and return to what they were when you turn it off.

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

New LanPilot features must respect it: add the setting to `HELD_OFF` in `openpilot/sunnypilot/lanpilot/family_mode.py`.

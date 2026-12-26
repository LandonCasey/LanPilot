# Parking guide

Shows on the comma's screen how to pull into your own parking spot. Experimental, off by default, and not yet
tried in a car. **It only shows.** You steer, brake and watch the driveway: it can't see people, pets, cars or
anything else in the way, and the walls it draws are only the measurements you typed in.

It works from printed markers, so it does nothing anywhere they aren't. The saved spots stay on the comma, in
`/data/lanpilot/parking_spots.json`. They aren't uploaded, logged or backed up.

It knows up to two spots, the carport and the one beside the house, and a stop point just before the ways to them
split. With only one spot, save it as the carport and skip the rest.

## Set it up

1. Make the markers with `tools/lanpilot/print_markers.py markers.pdf`, or add `--large` for ones that can be read
   from twice as far. Print at 100% and check the black square: 6.5 inches across, or 13 for large.
2. Put up at least two, better three, ahead of each parked spot and facing it, for example 0 to 3 on the back wall of
   the carport and 4 to 7 ahead of the spot by the house. **Use each number only once.** Spread them out, a few feet
   apart, at about the height of the hood to the windshield. They must be flat, stiff and unable to move. A marker flat
   on a wall beside the car can't be read, because the camera sees it edge-on.
3. Turn on **Settings > Steering > Parking Guide**. For 13 inch markers, turn on Large Markers and restart the car.
4. Park in the carport exactly where you want to end up, with the car on, and press Save at **Carport Spot**. Do the
   same beside the house with **Spot by the House**.
5. Stop just before the ways split, facing the way you drive in, and press Save at **Stop Point**. At least one spot's
   markers must be in view. If both spots' are, it learns how they lie to each other, and either will do later.
6. If a marker is out of view from a spot, back up until it and a saved one are both in view, stop, and press
   **Add More Markers**. If the way in starts with a turn, a marker you can see from the start of the turn helps most.
7. If the house is to the right at the stop point, turn on **House Is to the Right**.
8. Measure from the parked car to the wall on each side and in front, for each spot, and enter those.

If a marker moves, save its spot again, and then the stop point. The settings page shows how many markers each spot has.

At low speed and in Park, the screen outlines each marker the comma reads, with its number: green for a saved one, blue
for a new one, and orange where a saved one should be but isn't read. No outline at all means it can't read that marker:
check that there is white on all four sides of it. You can use this to try places for the markers before saving anything.

To undo a spot saved by mistake, press **Remove** beside it there.

## Use it

The guide comes up by itself below 10 mph once it recognizes the markers. The camera picture switches to the wide
camera, with your spots drawn on the ground and a white line where to stop. **You do the braking**: it says how far, then
Stop. Switch on the turn signal toward the spot you want, from about 20 feet before the line. A signal that was already on
from turning in doesn't count, so switch it off and on again. The other signal changes the pick.

From there a view from above shows beside the picture. If the picked spot's markers aren't in view until after the turn,
it says it can't see them: go by your own eyes until it does. When the markers drop out of view, the guide goes on by
the car's speed and the comma's gyro, for up to 80 feet, and says "no markers". It is then likely off by a foot or so,
so it stops giving inches to the walls until it reads one again.

In the last few feet the spot on the ground slides under the car, so go by the view from above there. The drawing
assumes a flat driveway: where yours slopes or bends, it will look a little off.

## Record the way in

For the automatic parking that is being built, with the [game controller](game-controller.md) and the guide both on:

1. Stop where the way in starts, before the turn. Press **A** on the controller. The screen says it is recording.
2. Drive into the spot slowly, steering with the controller as far as it can. Foot over the brake.
3. Stop where you want to end up and press **A** again, or shift to Park. It also ends above 10 mph and after 3 minutes.

It notes the way the car went, in meters from the start, and how the wheel followed the stick. The last 10 stay on the
comma, in `/data/lanpilot/parking_ways`. To read the last one, over SSH:
`cd /data/openpilot && python -m openpilot.sunnypilot.lanpilot.parking.record`

## How it works

`parkingd` finds the markers (AprilTags, tag36h11) in both road cameras, and works out where the car is from the saved
spot. It sends no messages, so it can't reach steering, gas, brakes or cruise. The screen moves the car along
from its speed and wheel angle between looks, and `parkingd` follows its speed and turning while no marker can be read.

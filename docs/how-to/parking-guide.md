# Parking guide

Shows on the comma's screen how to pull into your own parking spot. Experimental, off by default, and not yet
tried in a car. **It only shows.** You steer, brake and watch the driveway: it can't see people, pets, cars or
anything else in the way, and the walls it draws are only the measurements you typed in.

It works from printed markers, so it does nothing anywhere they aren't. The saved spot stays on the comma, in
`/data/lanpilot/parking_spot.json`. It isn't uploaded, logged or backed up.

## Set it up

1. Make the markers with `tools/lanpilot/print_markers.py markers.pdf`, or add `--large` for ones that can be read
   from twice as far. Print at 100% and check the black square: 6.5 inches across, or 13 for large.
2. Put up at least two, better three, ahead of the parked car and facing it. Spread them out, a few feet apart, at
   about the height of the hood to the windshield. They must be flat, stiff and unable to move. A marker flat on a wall
   beside the car can't be read, because the camera sees it edge-on.
3. Turn on **Settings > Steering > Parking Guide**. For 13 inch markers, turn on Large Markers and restart the car.
4. Park exactly where you want to end up, with the car on, and press **Save This Spot**.
5. If a marker is out of view from there, back up until it and a saved one are both in view, stop, and press
   **Add More Markers**.
6. Measure from the parked car to the wall on each side and in front, and enter those.

The guide comes up by itself below 10 mph once it recognizes the markers. The camera picture switches to the wide
camera with your spot drawn on the ground, and a view from above shows beside it. In the last few feet the spot on the
ground slides under the car, so go by the view from above there. The drawing assumes a flat driveway: where yours
slopes or bends, it will look a little off. If a marker moves, save the spot again.

## How it works

`parkingd` finds the markers (AprilTags, tag36h11) in both road cameras, and works out where the car is from the saved
spot. It sends no messages, so it can't reach steering, gas, brakes or cruise. The screen moves the car along
from its speed and wheel angle between looks, and stops advising 1.5 seconds after it last saw a marker.

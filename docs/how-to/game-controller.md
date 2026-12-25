# Game controller steering

Steer with a game controller from the driver's seat, below 4 mph, while you work the pedals. Experimental, off by
default, and not yet tried in a car. **Not for use from outside the car:** nothing here can brake for you.

## Set it up

1. Turn Jetlink off in **Settings > Models** and unplug the Jetson. The controller needs the comma's USB-C port.
2. Plug the controller in **with a cable**. With a wireless one, a lost connection can look like a stick held still.
3. With the car off, see over SSH whether the comma reads it. Pull each trigger and move the stick; nothing reaches the car:
   `cd /data/openpilot && python -m openpilot.sunnypilot.lanpilot.gamepad check`
4. Turn on **Settings > Steering > Game Controller Steering**. **Steer Without Cruise** must be on too, with
   **When to Steer > Steering on Brake** at Remain, or the steering stops whenever you brake.

## Use it

1. With cruise off and the car in Drive, turn on steering with the lane keeping button.
2. Below 3 mph, pull **both triggers**, keep them pulled, and steer with the left stick.
3. Keep your foot over the brake. Let go of either trigger, or turn the wheel by hand, and it stops steering.
   After a hand on the wheel, let go and pull both again.

From the first pull, lane keeping no longer steers. To get it back, turn steering off and on again.

It ends at 3.7 mph, when the controller is unplugged, and when cruise comes on. Then all steering is off, with a
chime, until you turn it on again. It can't start again until the car is below 3 mph and you pull both triggers anew.

## What to expect

- The car takes no steering commands from the comma below 0.7 mph, so it can't turn the wheel while stopped.
- The torque is capped, the same at every speed, and takes 1.3 seconds to build up. The wheels turn more easily
  once the car rolls. Whether it is enough for tight turns has not been tried.
- It does not work in reverse.

## The speed limit

Two programs on the comma check it 100 times a second: `controlsd`, which decides, and `card`, just before the command
goes to the car. They use the faster of the two speeds they have, and stop at 3.7 mph to leave room for the delay.

The panda, the separate safety chip, does **not** know this limit. To it, these commands look like lane keeping. It
still caps the torque and how fast it changes. And the limit is on the steering only: it does not slow the car down.

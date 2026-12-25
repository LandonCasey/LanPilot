# Game controller steering

Steer with a game controller from the driver's seat, below 4 mph, while you work the pedals. With alpha longitudinal,
the controller can also crawl and stop the car. Experimental, off by
default. Gas and brakes are not yet tried in a car. **Not for use from outside the car:** if the controller, the comma or its
software fails, only your foot can brake.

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

It ends at 3.7 mph, when the controller is unplugged, and when the car's own cruise comes on. Then all steering is off, with a
chime, until you turn it on again. It can't start again until the car is below 3 mph and you pull both triggers anew.

## Gas and brakes

Only with alpha longitudinal, so **the factory collision warning and braking are off**, and not in family mode. It does
not brake for people, cars, walls or anything else. Keep your foot over the brake the whole time.

1. Stop with your foot on the brake, cruise main on. Turn on steering and pull both triggers.
2. Press **SET**, with the triggers still pulled and the right stick in the middle. In this order: with a controller plugged
   in, SET does nothing below 3 mph until the triggers have been pulled.
3. Let go of the brake. The car should hold still.
4. Right stick **up** to crawl, at most 2.5 mph. How far you push is how fast. In the **middle** the car stops and holds.
   **Down** stops it harder.

Let go of either trigger, turn the wheel by hand, or unplug the controller, and the car brakes to a stop and holds.

**To take over, press the brake pedal.** That turns cruise off, and from then on nothing holds the car: it creeps when
you let go. Steering by controller goes on until you turn it off. Put the car in Park before you get out.

If it ends while it drives (unplugged, 3.7 mph, the setting off), it stops the car and holds it until you press the
brake or the gas pedal, or cancel cruise.

## What to expect

- The car takes no steering commands from the comma below 0.7 mph, so it can't turn the wheel while stopped.
- The torque is capped, the same at every speed, and takes 1.3 seconds to build up. The wheels turn more easily
  once the car rolls. Whether it is enough for tight turns has not been tried.
- It does not work in reverse.

## The speed limit

Two programs on the comma check it 100 times a second: `controlsd`, which decides, and `card`, just before the command
goes to the car. They use the faster of the two speeds they have, and stop at 3.7 mph to leave room for the delay.

The panda, the separate safety chip, does **not** know this limit. To it, these commands look like lane keeping. It
still caps the torque and how fast it changes, and gas and brakes at what openpilot may always use (2.0 and -3.5 m/s²).
It also turns gas and brakes off when you press the brake.

Above 2.5 mph the controller never adds gas, and at 3.7 it brakes to a stop. That is a command, not a guarantee: with
your foot on the gas, or if the comma's software stops, nothing slows the car, and it creeps by itself.

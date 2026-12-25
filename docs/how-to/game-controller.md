# Game controller steering

Steer with a game controller from the driver's seat, at low speed, while you work the pedals. With alpha longitudinal,
the controller can also drive and stop the car. How fast is a setting: 2.5 mph by default, 15 at most. Experimental, off by
default. Gas and brakes are not yet tried in a car. **Not for use from outside the car:** if the controller, the comma or its
software fails, only your foot can brake.

## Set it up

1. Turn Jetlink off in **Settings > Models** and unplug the Jetson. The controller needs the comma's USB-C port.
2. Plug the controller in **with a cable**. With a wireless one, a lost connection can look like a stick held still.
3. With the car off, see over SSH whether the comma reads it. Pull the left trigger and move the stick; nothing reaches the car:
   `cd /data/openpilot && python -m openpilot.sunnypilot.lanpilot.gamepad check`
4. Turn on **Settings > Steering > Game Controller Steering**. **Steer Without Cruise** must be on too, with
   **When to Steer > Steering on Brake** at Remain, or the steering stops whenever you brake.

## Use it

1. With cruise off and the car in Drive, turn on steering with the lane keeping button.
2. Below 3 mph, pull the **left trigger**, keep it pulled, and steer with the left stick.
3. Keep your foot over the brake. Let go of the trigger, or turn the wheel by hand, and it stops steering.
   After a hand on the wheel, let go and pull it again.

From the first pull, lane keeping no longer steers. To get it back, turn steering off and on again.

It ends a little above the top speed you set (3.7 mph by default), when the controller is unplugged, and when the car's own cruise comes on. Then all steering is off, with a
chime, until you turn it on again. It can't start again until the car is below 3 mph and you pull the trigger anew.

## Gas and brakes

Only with alpha longitudinal, so **the factory collision warning and braking are off**, and not in family mode. It does
not brake for people, cars, walls or anything else. Keep your foot over the brake the whole time.

1. Stop with your foot on the brake, cruise main on. Turn on steering and pull the left trigger once.
2. Press **SET**, with the right stick in the middle. You can let go of the trigger for it. In this order: with a controller plugged
   in, SET does nothing below 3 mph until the trigger has been pulled.
   One press is enough until you press the brake or it ends: letting go of the trigger doesn't cancel it.
3. Let go of the brake. The car should hold still. Pull the trigger again if you let go of it.
4. Right stick **up** to go. How far you push is how fast, and all the way is the top speed you set. In the **middle** the car stops and holds.
   **Down** stops it harder.

Let go of the trigger, turn the wheel by hand, or unplug the controller, and the car brakes to a stop and holds.

**To take over, press the brake pedal.** That turns cruise off, and from then on nothing holds the car: it creeps when
you let go. Steering by controller goes on until you turn it off. Put the car in Park before you get out.

If it ends while it drives (unplugged, too fast, the setting off), it stops the car and holds it until you press the
brake or the gas pedal, or cancel cruise.

In this mode openpilot's own set speed, which starts at 25 mph and can't go below 5, is not used. The screen may still
show it. While a controller is plugged in and has not taken over, **SET** does nothing below the speed where it ends.

## Top speed

**Settings > Steering > Controller Top Speed** has five steps. The distances are from a computer model of the car, on a
flat, dry road, from the moment the comma sees the change. **Nobody has measured them in the car.** Your own reaction
comes on top: at 10 mph the car covers 15 feet every second, at 15 mph 22 feet.

| Top speed | Ends at | Trigger let go | Stick to the middle | Stick all the way down |
|---|---|---|---|---|
| 2.5 mph (default) | 3.7 mph | 3 ft | 4 ft | 3 ft |
| 5 mph | 6.2 mph | 8 ft | 11 ft | 7 ft |
| 7.5 mph | 8.7 mph | 15 ft | 21 ft | 13 ft |
| 10 mph | 10.7 mph | 23 ft | 32 ft | 21 ft |
| 15 mph | 15.7 mph | 42 ft | 58 ft | 38 ft |

- These distances are only for the controller on gas and brakes. If you work the pedals, letting go does not brake.
- Try each step in an empty, flat place, and measure how far it takes to stop, before you go up one.
- From about 4 mph it brakes harder the faster you go, up to 3 m/s² for a released trigger. That is a firm stop: anyone
  behind you gets little warning. Downhill it takes longer, and if a stop drags on, it brakes harder still.
- With the wheel far over it slows to about 7 mph. In a turn that pulls hard sideways the stick can't tighten it
  further, only open it up. The faster you go, the
  wider that is: at 15 mph it can only make gentle turns. Below 6 mph neither changes anything.
- When steering ends in a turn, the wheel swings back toward straight. The faster you go, the wider the car runs. Keep
  your hands ready.
- During a drive, a new top speed counts from the next time you turn steering on.

## What to expect

- The car takes no steering commands from the comma below 0.7 mph, so it can't turn the wheel while stopped.
- The torque is capped, the same at every speed, and takes 1.3 seconds to build up. The wheels turn more easily
  once the car rolls. Whether it is enough for tight turns has not been tried.
- It does not work in reverse.

## The speed limit

Two programs on the comma check it 100 times a second: `controlsd`, which decides, and `card`, just before the command
goes to the car. They use the faster of the two speeds they have, and stop at the speed in the table.
Whatever the setting says, neither goes past 15.7 mph, to leave room for the delay below 16.

The panda, the separate safety chip, does **not** know this limit. To it, these commands look like lane keeping. It
still caps the torque and how fast it changes, and gas and brakes at what openpilot may always use (2.0 and -3.5 m/s²).
It also turns gas and brakes off when you press the brake.

Above the top speed the controller never adds gas, and where it ends it brakes to a stop. Down a steep hill the car can
still run a little past that before the brakes catch it. That is a command, not a guarantee: with
your foot on the gas, or if the comma's software stops, nothing slows the car, and it creeps by itself.

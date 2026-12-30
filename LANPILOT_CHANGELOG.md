LanPilot 2026-12-30
===================
* See which driving model is running, at the top right.
  Turn on Display > Show Driving Model on Screen.

LanPilot 2026-12-27
===================
* The Jetson's GPS receiver can use the Jetlink cable.
  It needs a Jetlink update that isn't out yet.

LanPilot 2026-12-26
===================
* LanPilot's settings can be changed from your phone.
  Pair in Cloud > sunnylink, then open sunnylink.ai.
* Parking Guide: remove a saved spot, and see marker counts.
* Parking Guide: outlines each marker it reads, with its number.
* Parking Guide: keeps guiding when the markers go out of view.
* Parking Guide: small or far markers are saved too.
* Controller: A records the way into your parking spot.

LanPilot 2026-12-25
===================
* Controller Top Speed: now also 15 mph. Default still 2.5.
* Controller: only the left trigger has to be pulled now.

LanPilot 2026-12-24
===================
* New, and off until you turn them on
  * Slow Without Asking: slows for limits by itself.
  * Slow for My Turns: slows as you did, with the signal on.
  * Ask to Pass: suggests passing a slower car on fast roads.
  * Parking Guide (experimental, display only).
  * Game Controller Steering: from the seat, at low speed.
  * Jetson GPS Receiver: use a USB GPS on the Jetson.
  * Record Routes: save drives to your map app.
* Controller steering now needs both triggers pulled.
* Controller: right stick goes and stops (alpha long only).
* Controller Top Speed: 2.5 (default), 5, 7.5 or 10 mph.
* If an update goes bad: docs/how-to/get-back.md on GitHub.
* Family Mode: turns off alpha longitudinal and LanPilot extras.
* Turns and stop signs from the map app show while driving.
* New chime for on-screen messages: two soft bamboo taps.
* The chime can be turned off for single turns in the map app.
* Speed Up Without Asking: on along with Slow Without Asking.
* Map app: see your speeds at a turn, and tune how it is taken.
* Speeds marked in the map app now count as speed limits.
* The map app can split a road where the speed limit changes.
* Map app: edit a marked road as a whole, and new blue colors.
* School zone speeds can be ignored outside school hours.
* Speed assist keeps an accepted limit if the sign blanks.
* Satellite count while driving, and a notice if a drive had no GPS.
* LanPilot logo at startup and on the home button.
* LANLINK in the sidebar shows the map app connection.
* Fixed: Ask to Pass crashed the driving screen.
* Fixed: Slow Without Asking used old or misread limits.
* Fixed: a sign misread for a moment could still slow the car.
* Fixed: map speed limits stayed on after GPS was lost.
* Fixed: school zones hid limits on nearby streets.
* Fixed: school hours could start late while stopped in a zone.
* Fixed: cruise + presses could be sent while stopped.
* Fixed: the parking guide could chime over and over at the stop.
* Fixed: one bad GPS reading could jump to another road.
* Built on zoompilot v2026.12.20.

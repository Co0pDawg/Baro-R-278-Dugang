# Baro-R-278-Dugang

This build has passed the file checks and circuit simulations below but has not yet been play-tested in game.

**This is not my original work.** The R-278 #Dugang is my modified copy of
[R-278 «Dugong»](https://steamcommunity.com/sharedfiles/filedetails/?id=2783973083), a Barotrauma submarine by
[its author](https://steamcommunity.com/profiles/76561198107776004) on the Steam Workshop. All original art and design
are theirs; removed on request.

This repo holds my copy, brought up to date for the current game. It isn't published on the Workshop.

## Install

Copy the `R-278 #Dugang` folder into `Barotrauma/LocalMods/` and enable it. It needs no other mod.
A campaign saves its own copy of the sub, so one already under way keeps the old version.

## Changes

See [CHANGELOG.md](CHANGELOG.md) for the details.

- **Reactor:** automatic control now matches the load smoothly, so it no longer overheats with two or more fuel rods.
- **Docked:** the "stops power generation when docked" switch really stops the reactor. If the dock supplies under
  80 % of the load for 5 seconds, the reactor starts again and keeps running until you undock or turn the switch off.
  Batteries that are switched on count as supply, so they run down first.
- **Airlock:** the reset command and emergency mode work from any point in a cycle, and a broken pump switches the
  airlock to emergency mode.
- **Lower hatch:** closes before the port undocks.
- **Alarms:** the medbay, engine room and oxygen room now raise both the flood and the pressure alarm.
- **Weapons charge rate:** goes back to 40 % when the alarm lever is off.
- **Door sensors:** ignore dead bodies.
- **Circuit boxes:** 332 loose logic parts now sit in 19 unlocked, labelled circuit boxes.

## Circuit boxes

| Room | Boxes |
|---|---|
| Electrical | Reactor control, Reactor readouts |
| Engineering | Reactor lamps, Searchlight and reactor emergency, Flood alarm, Pressure alarm, Fore alarm sensors, Fire alarm, Alarm state |
| Command room | Terminal, Guns and camera selector, Battery gauge, Sirens, Airlock pump |
| Airlock access | Airlock control |
| Engine room | Engine status |
| Lower docking port | Lower dock, Oxygen status |
| Upper docking port | Upper dock |

## Good to know

- One 80-power fuel rod carries up to about 2,700 kW. Ask it for more and the output drops instead, to about 2,190 kW
  at a 3,000 kW load, so load more fuel for heavier use.
- Going straight from a cold reactor to about 3,000 kW can start a small reactor fire while it warms up, as it did
  before.
- Switching the airlock to emergency mode while it is flooded and the outer door is shut opens the inner door at once,
  so the airlock's water comes in. A pump that breaks while the airlock is flooded does the same by itself. This is
  deliberate: with a broken pump nobody could get out otherwise.
- The weapons charge slider is overridden by the alarm lever; use the terminal command `Weapons charge rate <value>`.

## Tools

`tools/` holds the Python scripts that build, check, diff and simulate the submarine (a `.sub` is gzip-compressed
XML), and `tests/` holds their tests. `python -I tools/build.py` rebuilds the sub from
`base/R-278 #Dugang 1.0.0.sub`; `python -I tools/check.py "R-278 #Dugang/R-278 #Dugang.sub"` checks it;
`python -I tools/changegraph.py` lists what changed.

The tools need Python 3.12 and a local Barotrauma install: set `BAROTRAUMA_DIR` to your game folder. The tests run
with `python -I -m pytest tests -q`. The simulated scenarios use 2 worker processes and 8 shuffled update orders each;
`DUGANG_SIM_WORKERS` (capped at a quarter of the cores) and `DUGANG_SEEDS` change that.

## Licence

The MIT licence covers the scripts in `tools/` and their tests in `tests/` only. It doesn't cover the submarine,
which stays the work of its original author and uses the game's art. See [CREDITS.md](CREDITS.md).

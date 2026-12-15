# Changelog

## 1.1.0 (2026-12-15)

Built from 1.0.0 (April 2023) for game version 1.15.38.1. Checked and simulated, not yet play-tested in game.

### Fixed

- **Reactor automatic control** switched between full power and nothing, which overheated the reactor with two or more
  fuel rods. Turbine is now load / 32 and fission is turbine x 77 / fuel.
- **Docked hold** set only the fission rate to 0 while automatic control kept driving both. It now switches automatic
  control off and holds both at 0. If the dock supplies under 80 % of the load for 5 s, or its junction box
  is broken and sends no readings, the hold lets go until you undock or turn the switch off.
- **Weapons charge rate** stayed at 100 % after the alarm lever was turned off. It returns to 40 %.
- **Airlock reset** flipped nine relays, so it broke an airlock that was working. It now sets each one to its idle
  state, and the end of a cycle does the same.
- **Airlock emergency mode** toggled both doors, so both could open to the sea. The buttons now move the outer door
  and the inner door does the opposite. It also works at once during a cycle.
- **Broken airlock pump** (10 % condition or less) puts the airlock in emergency mode until it is repaired.
- **Lower hatch** closes when you press undock, before the port lets go.
- **Alarms:** the medbay was missing from the flood alarm, and the engine and oxygen rooms from the pressure alarm.
- **Door motion sensors** (13) ignore dead bodies.
- The description names the sub Dugang. Two logic parts wired to nothing are gone.

### Changed

- 332 logic parts moved into 19 unlocked, labelled circuit boxes, with the same connections. 51 wires that would have
  doubled a signal at a box pin were merged into the wire beside them. Wires into a box run hidden; six of them were
  visible before.

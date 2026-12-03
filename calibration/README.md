# Virtual duplex calibration

Use these files to calibrate the manual whole-stack duplex settings on the
Brother MFC-7360N.

- `duplex-letter-4.pdf` — four pages, two sheets
- `duplex-letter-5.pdf` — five pages, three sheets, last back blank

Every page has a TOP bar, corner labels, a LEFT edge line, a page number, and a
top-left marker. A mirrored or upside-down back side is easy to spot.

## Calibrated result for the MFC-7360N

The current lounge printer is calibrated with:

```text
frontOrder = descending
backOrder = descending
longEdgeBackRotation = 0
shortEdgeBackRotation = 180
reload = flip the whole stack once about the vertical/long edge
```

The reload motion is the same for long-edge and short-edge. The software
rotation is the only difference.

Odd page counts are handled automatically: the agent inserts a blank back in the
correct position so the last sheet keeps its blank back and the other sheets stay
paired.

## Prerequisites

1. Enable calibration overrides temporarily:

   ```nix
   ieee-tamu.printing.virtualDuplex.calibration = true;
   ```

2. Deploy the print host.
3. Copy the calibration PDF to the print host, or run the commands over SSH.
4. Use one copy only.
5. Clear the output tray and main paper tray.
6. Do not print anything else while calibrating.

The agent pauses the physical queue while waiting for the reload. Do not use
the single-sheet manual feed slot for the stack; use the main paper tray.

## Start a trial

From the print host:

```bash
curl -s -X POST \
  'http://127.0.0.1:8788/print?filename=duplex-letter-4.pdf&duplex=long-edge&frontOrder=ascending&backOrder=descending&backRotation=0' \
  -H 'Content-Type: application/pdf' \
  --data-binary @duplex-letter-4.pdf
```

The response contains a virtual job ID such as `duplex_ab12...`.

Check status:

```bash
curl -s http://127.0.0.1:8788/status
```

When the state is `awaiting-reload`:

1. Remove the entire printed stack.
2. Do not sort, fan, or remove sheets.
3. Flip the whole stack over once about the vertical/long edge, like turning a page.
4. Place it in the main paper tray.
5. Continue:

```bash
curl -s -X POST http://127.0.0.1:8788/duplex/continue \
  -H 'Content-Type: application/json' \
  -d '{"jobId":"duplex_ab12..."}'
```

To abandon a trial instead of printing the backs:

```bash
curl -s -X POST http://127.0.0.1:8788/cancel \
  -H 'Content-Type: application/json' \
  -d '{"jobId":"duplex_ab12..."}'
```

## What to inspect

For the 4-page sheet:

```text
sheet 1: page 1 front, page 2 back
sheet 2: page 3 front, page 4 back
```

Check:

- Is page 2 on the back of page 1?
- Is page 4 on the back of page 3?
- Is the back text upright?
- Is the back text mirrored?
- Is the TOP bar on the correct edge?

For the 5-page sheet:

```text
front: 1, 3, 5
back:  4, 2
back of page 5: blank
```

## Adjustments

| Observation | Change |
| --- | --- |
| Page 2 on back of 3, page 4 on back of 1 | reverse `backOrder` |
| Page 2 on back of 1, page 4 on back of 3 | `backOrder` correct |
| Backs upside down | toggle the relevant `backRotation` between 0 and 180 |
| Backs mirrored | fix the reload face/axis; rotation will not fix mirroring |
| Both binding modes need the same rotation | verify the long/short-edge labels |
| Page 5 back is not blank | check the odd/even split |
| Top sheet after reload is wrong | adjust `frontOrder` or the reload instructions |

Prefer changing software ordering and rotation over changing the physical
reload process. The goal is one fixed whole-stack reload animation.

## Recommended trials

Run each of these on the 4-page file, then repeat the winning settings on the
5-page file.

### Long edge

```text
duplex=long-edge
frontOrder=ascending
backOrder=descending
backRotation=0
```

If the back is upside down, try `backRotation=180`.
If the pairing is reversed, try `backOrder=ascending`.

### Short edge

```text
duplex=short-edge
frontOrder=ascending
backOrder=descending
backRotation=180
```

If the back is upside down, try `backRotation=0`.
If the pairing is reversed, try `backOrder=ascending`.

### Page-range check

After the main settings pass, test a selected range such as `pages=2-5`:

```text
selected: 2,3,4,5
front:    2,4
back:     5,3
```

Verify that the selected pages still pair correctly.

## Lock in the result

Record the final values:

```text
frontOrder = ...
backOrder = ...
longEdgeBackRotation = ...
shortEdgeBackRotation = ...
```

Set them in `ieee-tamu.printing.virtualDuplex`, set `calibration = false`, and
deploy again. Then run one final 4-page and one 5-page print through the normal
Discord and lounge interfaces.

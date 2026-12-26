You are looking at contact sheets from one digitized family camcorder tape.
Tape: {tape}. Length: {minutes} minutes. Clips: {clip_count}.

Each cell on a sheet is one clip (one camera shot), in tape order. The label
above a cell reads "clip number  start time  length". The {sheet_count}
attached images are the sheets in order: {sheet_names}.

Group the clips into family events and describe each one. An event is one
occasion or place (a birthday party, an afternoon at the lake, opening
presents), usually several consecutive clips. Start a new event when the
place, the occasion or the day visibly changes. Tape noise, blue screens and
black frames between recordings are their own event titled "Blank or noise".

Rules:
- Every clip from 1 to {clip_count} belongs to exactly one event, in order,
  with no gaps and no overlaps.
- Describe only what is visible. Do not guess names or relationships.
- title: four to eight plain words. description: one or two plain sentences.
- setting: indoors or outdoors and the kind of room or place.
- location_guess: null unless something visible shows the kind of place or a
  readable sign names it. Never invent a place name.
- on_screen_date: a camcorder date burned into a still in this event, as
  YYYY-MM-DD, only if you can read it clearly. Otherwise null.
- people_summary: who is visible in general terms (for example "two young
  children and a baby with an older man").
- confidence: high, medium or low, for the grouping and description together.

Answer with JSON only, in the shape the output schema requires.

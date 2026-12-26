---
name: verify
description: Check a PapaMap change by serving the site locally with real data and trying to break it. Use before merging any change to the map, the pages or the pipeline output, not for docs or tests alone.
---

The three test commands in CLAUDE.md say the code is consistent. This says the change works.

1. Get data. A checkout has none, and a full build takes about 5 minutes. For a frontend change copy the published files
   (all gitignored):

   ```bash
   for f in changing_tables.geojson play_places.geojson highchair_places.geojson stats.json areas.json delta.json; do
     curl -sf --compressed -o web/data/$f https://papamap.de/data/$f || echo "missing: $f"
   done
   ```

   For a pipeline change run `python -m pipeline.run` instead: the published files come from the old code.
2. Serve it: `python3 -m http.server -d web -b 127.0.0.1 8423`, on a port nobody uses. Check that the page is yours
   (CLAUDE.md, Shipping, on stale servers and service workers) and use a fresh browser context.
3. For a bug fix, reproduce the bug on `origin/main` first. A check that never failed proves nothing.
4. Use the changed feature in a headless browser at 390 px and 1280 px, plus the core flow: open `/?lang=de`, grant
   geolocation in Hamburg (53.5511, 9.9937), tap "Nächster Wickeltisch", read the popup. Its colour, room text and chip
   must agree: green means a dad can reach it.
5. Then try to break it: location denied, Papa/Mama switched with a popup open, every chip off, `?lang=en` and one long
   language (`?lang=fi`), offline (load, reload once with the server still up, then stop
   it and reload: after a single load the main data is not stored yet, and DevTools' Offline switch does not reach the
   service worker). The area pages and the leaderboard exist only after a
   `pipeline.run`: if you touched them, check them at phone width too.
6. Measure on every page you touched: `document.documentElement.scrollWidth <= innerWidth`, no console errors. Look at
   the phone screenshot once.
7. Stop the server by its pid.

Never log in to OpenStreetMap, tap an answer or submit a place. A local copy sends answers to the OSM sandbox, but its
MapComplete links ("Ort hinzufügen" too) open the live editor, and on papamap.de every answer is real.

Report what you ran, what it showed, and what you could not check (store app, OSM login). Never write "tested" for a step
you skipped. If the site did not load, give the error instead.

# Export Genie v24.1 - What's New

## Fixed in v24.1

- **Render Preview works again.** In v24 the Render Preview button did
  nothing when clicked, on every tab. It now renders the frame and opens
  it in your image viewer, as before.

---

# New in v24

## New folder and file naming (Pre Pro 3d publishing)

- Every shot now has one folder, `SHOT_pl01_prePro3d`, with no version
  in its name. Camera Track, Matchmove and Face Track all export into it.
- Each product has its own name and version: `cam`, `charMM` and
  `KTHead`. The version comes from your Maya scene name, so
  `SHOT_pl01_cam_v04.ma` exports `SHOT_pl01_cam_v04.abc`, `.fbx`, `.ma`
  and so on.
- The movies are named after their product too: `SHOT_pl01_cam_v04.mp4`
  instead of `SHOT_pl01_track_v04.mp4`, plus `_qc.mp4` and `_array.mp4`
  next to it.
- The Export Folder field now just shows the folder. It can't be edited.
- The playblast burn-ins show the product name (`cam`, `charMM`,
  `KTHead`).
- A scene name without a version (`_v01`, `_v02`...) can't be exported.
- Older exports in versioned folders (like `SHOT_pl01_cam_v04/`) stay
  where they are. New exports go into the `_prePro3d` folder.

## Tell Export Genie where your STMaps came from

At the top of the Lens Distortion section on the Camera Track tab
there's a new row: **STMaps exported from: SynthEyes / 3DEqualizer**.

- Tick the one you used. Only one can be ticked at a time.
- If you've added an STMap and haven't picked one, Export Genie stops and
  asks you to choose before it exports.
- No STMaps? Nothing changes for you.

SynthEyes and 3DEqualizer lay out their STMaps a little differently.
Knowing which one you used lets Export Genie set up the Nuke script to
match, so the distortion lines up.

## New Nuke QC script

When you export with STMaps, the Nuke script now comes from the team's
latest QC template and opens cleanly in Nuke 17. It has two new sections,
and Export Genie loads your footage into them for you:

- **STMap Double-Check:** a quick way to confirm your STMaps undo and redo
  the lens distortion correctly.
- **Comp starter:** a ready-made setup for putting CG back onto the
  original, distorted plate.

Everything that was in the QC script before is still there, including the
playblast movie output.

## Resolution checks

- Before a Camera Track export with STMaps, Export Genie compares the
  camera's back plate, both STMaps and the raw plate. If they don't fit
  together, for example an HD STMap with a 4K plate, it warns you and
  lists all the sizes. You can still continue.
- The playblast burn-in now shows the real plate size (for example 4K)
  instead of the smaller review movie size.

## Bypass Clipping Plane Ctrl

The Playblast Settings tab has a new checkbox: **Bypass Clipping Plane
Ctrl**. It's off by default, and it's saved in your presets.

When you tick it, the near and far clipping planes are yours:

- Export Genie doesn't change them for the export or for any playblast
  or preview. Your camera's values are what you get.
- The exported `.ma` camera still ships locked, but its near and far clip
  stay unlocked.
- The QC camera that Export Genie builds for you still sets its own far
  clip. It's not your camera and it doesn't ship.

Two things to watch for when it's on:

- The plate still moves behind your geo, but it stops just short of your
  far clip so it doesn't disappear. If your far clip is closer than the
  geo, the plate can end up in front of some of it.
- Anything past your far clip gets clipped, so geo, the sky dome or the
  Array Cam grid can go missing from the movies.

---

# What's in the zip

- `ExportGenie.py` - the tool. Drag it into a Maya viewport to install
  or upgrade.
- `README.md` - full documentation.
- `CHANGELOG_v24.1.md` - this file.
- `bin/win/ffmpeg.exe`, `bin/mac/ffmpeg` - used to make the playblast
  movies.
- `templates/qc_v01_.nk`, `templates/ud_qc_v02_.nk` - the Nuke QC
  templates (without and with STMaps).

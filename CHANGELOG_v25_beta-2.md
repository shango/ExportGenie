# Export Genie v25_beta-2 - What's New

## New folder layout (Pre Pro 3d publishing)

- Set **Export Root** to the shot folder, for example
  `Publish_07/INCA3002`. Export Genie writes into
  `_prePro_3D/<shot>_<plate>_prePro_3D/` under it.
- Each product now gets its own versioned folder inside it:
  `<shot>_<plate>_cam_v04/`, `<shot>_<plate>_charMM_v04/`,
  `<shot>_<plate>_KTHead_v04/`. The After Effects folder sits inside the
  cam folder.
- If you pick the `_prePro_3D` folder or the `<shot>_<plate>_prePro_3D`
  folder as the root instead, it isn't doubled. You end up in the same
  place.
- Export Genie only creates folders that are missing. Anything already
  there (`_wip/`, `_old/`, STMaps, other versions) is left alone.
- The empty Export Root field now shows a hint for which folder to pick.

## Playblasts are .mp4 only

The QuickTime (.mov) and PNG sequence playblast options are gone. Every
playblast is an H.264 .mp4, and no QuickTime install is needed.

## Fixes

### Movies and burn-ins
- Names with an apostrophe, `%` or a backslash no longer break the
  burn-ins or go missing from them. Names with accented or non-English
  letters work too, including your artist name.
- If ffmpeg can't burn in text, you now get a warning. Before, the
  burn-ins just went missing without any message.
- On Windows, no console window flashes up during the export.
- If a multi-pass composite playblast fails, the export now says so.
  Before, it quietly wrote a single-pass movie and reported success.
- Frames left over from an earlier run no longer end up in a new movie.
- After a playblast, Export Genie restores your shader assignments
  (per face, too), isolate select and color management settings exactly
  as they were.

### USD, FBX and rigs
- USD export no longer deletes cameras or geo that sit at the top of the
  scene.
- Fixed a double deformation on rigs where controls drive the body
  morph through utility or driven-key nodes.
- The FBX camera stays named `cam_main`, and an animated focal length now
  comes through in the FBX.
- A mesh animated only by keyed vertices (no deformer) is now exported
  with its motion. Before, it was treated as static.
- Small local deformations, like a blink or one-vertex cluster, are now
  detected.

### Scene safety
- The scene restores correctly after an export even when it uses
  references with relative paths.
- If a reference goes missing during restore, Export Genie keeps a copy
  and tells you, rather than leaving you in a changed scene.
- Clicking Maya's close button in the middle of an export no longer
  interrupts it.

### Checks before export
- The `cam_main` check only looks at the camera you picked.
- A playblast, Array Cam or Nuke export now asks for a camera if none
  is set.
- Fixed a crash when two groups in the scene share a short name.
- Preset loading and deleting handle bad or missing presets cleanly.
- Pressing Esc on an Export Genie dialog now picks the safe choice.

### After Effects, STMaps and Nuke
- Paths and names with apostrophes or non-English letters no longer
  break the After Effects script.
- Geo and cameras inside rotated groups now line up in After Effects.
- Scenes that don't use centimeters are now placed at the right scale in
  After Effects.
- The After Effects camera zoom now follows the camera's film fit.
  Export Genie warns you about a squeezed lens or a film offset.
- Tracker nulls now reach After Effects.
- The lens effect is named "Lens Undistort", to match its label.
- STMaps with a cropped data window or differently named channels now
  read correctly. Tiled, deep and multipart EXRs get a clear error.
- Nuke scripts open correctly when the shot name has spaces or special
  characters.

### Export prep
- When the plate size is unknown, the `.ma` keeps your render
  resolution. Before, it was overwritten with 1920x1080.
- An Alembic camera that sits under a rig group is now exported.
- OBJs for After Effects are now correct for meshes with locked
  transforms.
- Nested references are all imported before an FBX export.
- TIFF plates report their size correctly.
- Folders with `[` in the name now work.

### Install and launch
- After an upgrade, the panel always runs the new code.
- The install splash screen closes even when the install fails.
- Reinstalling no longer adds a second shelf button.

---

# What's in the zip

- `ExportGenie.py` - the tool. Drag it into a Maya viewport to install
  or upgrade.
- `README.md` - full documentation.
- `CHANGELOG_v25_beta-2.md` - this file.
- `bin/win/ffmpeg.exe`, `bin/mac/ffmpeg` - used to make the playblast
  movies.
- `templates/qc_v01_.nk`, `templates/ud_qc_v02_.nk` - the Nuke QC
  templates (without and with STMaps).

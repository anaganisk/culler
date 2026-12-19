# Safety rules for user files

Culler handles people's irreplaceable photos. These rules are not up for trade-offs. Every rule needs a test, written before its implementation. Changing a rule needs the user's explicit approval and an entry in `DECISIONS.md`.

## Reading

1. Scanning and analysis only read. Culler writes inside a library only to (a) the holding area, (b) XMP sidecars when the user turned that on.
2. Symlinks are never read through when scanning or showing.

How showing a photo meets these rules (6d, recorded in `DECISIONS.md`; not a new rule): the full-size route reads only the photo's measured file, only after the checks a preview makes (no link, inside its library, a plain file, not held), and the file it opens is the file it checked (same device, inode, size and modified time, read from the open handle). On Windows, and for a folder link in the middle of a path, a link may be opened, but nothing is read through it: the open file is compared with the checked one before a byte is read, and a mismatch is 404 (for a picture Culler makes, see the first known limit). A JPEG is passed on as it is from that handle; nothing is written inside the library. Pictures Culler makes (previews, and full-size pictures of RAW, TIFF and HEIC) are written only under Culler's own cache folder, and only files that resolve inside `cache/full/` are ever removed to keep its size down, oldest written first.

Known limits:
- A picture Culler makes is decoded from the path after the checks, as previews are, so a file swapped in that instant could be read (residual risk, accepted).
- On Windows a JPEG being passed on, like a preview being made, holds its file open: Move of that photo fails meanwhile and is skipped with its reason.

## Removing: three steps, always

**Step 1, plan.** The user picks photos (or "all rejects"). Culler builds a plan: every file that would move (RAW, JPEG, sidecars), total size, and a list of photos it won't move and why. Nothing moves yet.

A photo is **blocked** from a plan when:
- it is marked as a keeper;
- a file changed since indexing (size or modified time), or is missing;
- a path is a symlink, or resolves outside its library folder;
- removing it would leave its stack with no photo;
- it is already in the holding area.

Updating a library cancels its open plans, so a plan always shows every file it would move.

**Step 2, confirm and move.** The user types the number of photos. The plan is single-use and expires after 15 minutes. At that moment every check above runs again against the disk, and also:
- if the photo has byte-identical copies, at least one copy that stays is re-hashed and must match exactly;
- a failure on one photo skips that photo, never the rule.

Files move to `<library>/.culler-holding/<batch-id>/`, keeping their relative paths. Same disk, so it's a rename: instant and reversible. If any file of a photo fails to move, that photo's files already moved are put back. The journal records the batch before and after.

**Step 3, empty.** A second confirmation (type `empty`). Default: system Trash / Recycle Bin (`send2trash`). Permanent deletion is a separate opt-in in that dialog. Only paths inside a `.culler-holding` folder can ever be emptied.

## Undo
- "Put them back" restores a batch to the exact original paths. If a file with the same name has appeared there since, that photo is not restored and the UI says why.
- A photo whose files you moved back yourself, all unchanged, counts as restored.

## Never
- Delete or move a file not in the catalog.
- Act on a plan that wasn't confirmed by the user in the UI.
- Remove anything from a cloud source without a separate, approved design for that source.
- Run removal code in tests outside a temp directory.

## Local server
- Binds to 127.0.0.1 only. Rejects requests whose Host isn't localhost (DNS-rebinding).
- Every state-changing request needs the per-launch token embedded in the page.

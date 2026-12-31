# Gentoo Install Script

A user-friendly interactive installer for Gentoo (AMD64), guiding through the
Gentoo Handbook from "About the installation" to "Finalizing". Python 3,
standard library only — no installation step and no extra packages.

> Status: Round 1 (skeleton) in progress. The installer itself is not ready
> yet; only the framework is being built. See `SPEC.md` for the plan.

## Running it from a USB stick

The installer runs on a booted Gentoo **minimal installation CD**. The script
itself travels on a separate USB stick, but it is **copied onto the live
image first and run from there** — do not run it directly from the USB stick
(FAT32 has no executable permissions, and unmounting the stick mid-install
would remove the running script).

1. Boot the minimal installation CD (you are logged in as `root`).
2. Find the script USB stick with `lsblk`, then create a folder for the
   script and mount the stick separately (the target system will later be
   installed under `/mnt/gentoo`, so keep the script in its own folder):

   ```sh
   lsblk
   mkdir -p /mnt/installscript /mnt/usb
   mount /dev/sdX1 /mnt/usb
   ```

   (Replace `/dev/sdX1` with the actual device from `lsblk` — check carefully
   that it is the USB stick, not the target disk.)

3. Copy the script to `/mnt/installscript` on the live image:

   ```sh
   cp -r /mnt/usb/gentoo-install-script /mnt/installscript/
   ```

4. Run it:

   ```sh
   cd /mnt/installscript/gentoo-install-script
   python3 install.py
   ```

   The script's progress state and logs are stored under `/root` on the live
   image, so they survive restarting the installer during the same boot.

Useful flags once the skeleton exists: `--dry-run` (never execute a command)
and `--help`.

## Development

Work happens on the `dev` branch; `master` holds stable releases only.
See `AGENTS.md` for the rules and workflow, and `SPEC.md` for the round-by-round
plan and decisions.

# Machine setup runbooks

## Mack (macOS, Apple Silicon)

- Review the Dock order in `profiles/mack.json` (`desktop.pinned-apps`, `taskbar`). `--apply` makes the Dock's app side exactly that list and unpins everything else; folders such as Downloads stay. `--audit` names what would be unpinned. `--apply` saves the previous Dock settings and prints the command to restore them. To leave the Dock alone, remove `desktop.pinned-apps` from `configuration_includes` and `configuration_settings`.
- On the build workstation, run `.\Build-Distribution.ps1 -Profile mack` and review the generated archive and SHA-256 file.
- If Homebrew is missing, install Xcode Command Line Tools and Homebrew using their official interactive instructions first.
- On Mack, run the versioned USB installer (for example, `install1-4.sh` for version `0.1.4`). It verifies the archive and installs the bundle to `~/mcfg`; it does not install applications or apply configuration. Apps and configurations are one pool, converged by `--apply` in dependency order. The macOS tunnel flow requires WireGuard CLI tools, not the optional GUI app.
- Open and sign in to 1Password. In **Settings > Developer**, enable **Integrate with 1Password CLI**; then run `op vault list` in the same terminal and approve the integration prompt.
- Run `bash ~/mcfg/configuremachine.sh --bootstrap`.
- Create/confirm the `MachineConfigs` 1Password item `ssh_authorized_keys` (`content`) with the public keys allowed to log in to Mack, plus `smb_storage` (`username`, `password`) and `wireguard_server` (`public_key`, the TalosVPN server's public key).
- Run `bash ~/mcfg/configuremachine.sh --profile mack --dry-run` and review the execution order.
- Run `bash ~/mcfg/configuremachine.sh --profile mack --audit` for the read-only status of every app, configuration and readiness check. If 1Password is signed out, it asks: `t` signs in to test it, `s` or Enter skips it. A skipped check is listed but doesn't block convergence. Use `--non-interactive` to skip without being asked.
- Run `bash ~/mcfg/configuremachine.sh --profile mack --apply`; approve any 1Password, Keychain or Finder prompts and confirm the storage share mounts at `/Volumes/storage`. The run turns on Remote Login, sets Mack to never sleep, wake for network access, and restart after a power failure (sudo prompts), then prints the `ssh user@host.local` command to use.
- The WireGuard step either migrates the tunnel written by earlier bundles (`~/.config/wireguard/MachineConfigs-SMB.conf`; keeps its key and address, renames the old file) or enrolls a new one: register the client public key it prints on the WireGuard server and enter the assigned `10.8.0.x/32` address. It then installs the boot LaunchDaemon (the tunnel returns after reboots) and the endpoint-switch daemon. On the home LAN, `sudo "/Library/Application Support/MachineConfigs/wireguard/endpoint-switch.sh" --diagnostic TalosVPN vpn.wg.emullen.net 51821 192.168.8.10 149.28.74.138 10.8.0.10 20 12` should select `192.168.8.10:51821`; the log is `/Library/Logs/MachineConfigs/wireguard-endpoint-switch.log`.
- Over SSH (`ssh -t mack '…--apply'`), the 1Password desktop app is unreachable, so `--apply` asks for your 1Password account password once and keeps the session in memory for that run only; it signs out when the run ends. The first time, if the audit says no account is set up for password sign-in, run `op account add --address my.1password.com --email <your email>` once by hand on Mack (it asks for your Secret Key and password). Set `MCFG_OP_SIGNIN=app` or `manual` to override the SSH detection. If your account requires a hardware security key, use Screen Sharing and run `--apply` in a local Terminal instead.
- Before leaving the machine, confirm from another computer that `ssh` works. If the audit reports the firewall blocks all incoming connections, decide whether to turn that off in System Settings > Network > Firewall > Options. The audit's "Warnings" section says whether FileVault is on. If it is, an unplanned reboot needs a local unlock before SSH is available; for planned remote reboots use `sudo fdesetup authrestart`.
- Run `--audit` again; resolve everything under **Needs attention** before considering setup complete (exit code 0 means converged). Items under **Manual review** (for example Firefox, RustDesk, Xcode) don't block convergence; check them by hand.
- WireGuard: the first `--apply` records the client public key (`/etc/wireguard/TalosVPN.client-key`) and prints it; the server's peer entry must list exactly that key. If the audit later reports the key changed (DRIFT), register the new key on the server, then `sudo rm /etc/wireguard/TalosVPN.client-key` and rerun `--apply`.
- System preferences beyond the cataloged consumers are not configured by this phase.

## Windows

- No Windows machine profile or SMB consumer is currently available; do not run a Windows bundle for this setup.
- Windows SMB mounting remains unimplemented.

## Linux

- No Linux machine profile or SMB consumer is currently available; do not run a Linux bundle for this setup.
- Linux SMB mounting remains unimplemented and should be reported as unresolved.

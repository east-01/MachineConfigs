# Windows setup runbook (Windows 11 x64)

For Mack (macOS), see the [Mac runbook](runbook-mac.md).

These steps work for any Windows profile in `profiles/` (for example `winvm` or `desktop`). In the commands, replace `<profile>` with the profile ID, `<hostname>` with that profile's `identity.hostname`, and `<user>` with your Windows user name on the target. Run every target command in a normal (not administrator) PowerShell window in your home folder unless a step says otherwise.

1. **Before resetting a machine, save what a reinstall can't recreate.** Build and deliver the bundle first (step 5), adding `-BeforeExport` if this machine's SSH key was never saved. On the machine, at the desktop with `Z:` connected, check and then export:

   ```powershell
   powershell -NoProfile -ExecutionPolicy RemoteSigned -File mcfg\configuremachine.ps1 -Profile <profile> -Audit
   ```

   ```powershell
   powershell -NoProfile -ExecutionPolicy RemoteSigned -File mcfg\configuremachine.ps1 -Profile <profile> -Export
   ```

   - **What export saves:** the SSH key pair, the WireGuard key and address, and Unison's `config.ini`, each into this machine's folder under `Z:\Documents\MachineSecrets`. It changes no configuration. The WireGuard key needs one UAC approval and a running tunnel.
   - **Continue only when it ends with `Safe to reset: yes`**, and read any warnings it lists. A tunnel you made by hand in the WireGuard app is reported, not exported. If you'll enroll a new key after the reset (the decision for `desktop`), that is the one item you may leave unresolved: every other export must be CONVERGED, and the result still says `no`.
   - **Collisions:** if the share holds different files, it asks before backing them up (in `backup\`) and replacing them.
   - **After exporting:** set `ssh.identity` to `"mode": "existing"` if it was `generate`, then build the reinstall bundle **without** `-BeforeExport`. That bundle holds private keys: delete it, its archive and its copies once the machine is installed. You can then archive the exported files in 1Password and remove them from the share; put them back before any later build.
   - **Unison:** run a final sync. Export warns about an old one but can't see edits made since the last sync. Save any `.prf` you changed only on this machine; the others come back from `Z:\Documents\UnisonProfiles`.
   - **WSL:** if Ubuntu holds anything you need, export it: `wsl --export Ubuntu <path>\ubuntu.tar`.
   - **Your files:** Desktop, Documents, Downloads, Pictures, and the `%USERPROFILE%\OneDriveOld` archive if it holds anything you want.
   - **Nothing else:** applications, settings and secrets come back from the profile and 1Password.
   - **On a VM:** take a snapshot before resetting, and another before the first `-Apply`.

2. **For a VM only, turn on nested virtualization** (once, on the host, with the VM shut down).
   - WSL, Docker and Ubuntu need it. Without it everything else still works, and those three are reported as unresolved.
   - Hyper-V, in an administrator PowerShell on the host (use the VM's name in Hyper-V):

     ```powershell
     Set-VMProcessor -VMName <vm-name> -ExposeVirtualizationExtensions $true
     ```

   - Other hypervisors have their own setting. Skip this step on a physical PC.

3. **Prepare Windows** (once, at the machine's desktop).
   - Install all Windows updates. Start menu pins need Windows 11 24H2 with KB5062660 or newer.
   - During setup, skip OneDrive's offer to back up your folders. This avoids a stop in step 8.
   - For SCP delivery only, turn on the SSH server in an administrator PowerShell, and set the network to **Private** in Settings (Windows' SSH firewall rule covers only Private networks). With USB delivery, skip the SSH server; `-Apply` does it later. But for a profile with `ssh.remote-login` (such as `winvm`) still set the network to **Private**, or Remote Login is reported as DRIFT and remote shutdown waits for another run.

      ```powershell
      Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0
      ```

      ```powershell
      Set-Service sshd -StartupType Automatic; Start-Service sshd
      ```

   - Name the computer `<hostname>`, in an administrator PowerShell. The configurator refuses any other name. This restarts the machine.

      ```powershell
      Rename-Computer -NewName <hostname> -Restart
      ```

4. **Check the inputs on the build workstation.**
   - Review `profiles/<profile>.json`: its groups, the taskbar and Start order, and the `ssh.identity` mode. Use `generate` for a machine's first install, and `existing` once its key is saved (step 1).
   - Review the apps `windows.clear-apps` will remove: its `remove` list and `remove_dropped_packages`. Use `mcfg audit -v` to list IDs under "Unmanaged on this machine". See [Clearing apps](specs/clear-apps.md).
   - The `MachineConfigs` vault in 1Password has the items the profile uses: `ssh_authorized_keys` (`content`), `smb_storage` (`username`, `password`), `ssh_known_hosts` (`content`: the [trusted host keys](specs/ssh-known-hosts.md)), `wireguard_server` (`public_key`) and, for `power.remote-shutdown`, `remote_shutdown` (`public_key`).
   - `distpy/source-roots.json` maps this workstation's `scripts` and `machine-secrets` roots, and those folders are reachable (for example, `Z:` is mounted).

5. **Build and deliver the bundle** from the build workstation.

   ```powershell
   .\Build-Distribution.ps1 -Profile <profile> -Bump patch -Delivery scp -SshTarget <user>@<hostname>
   ```

   - Use `-Delivery usb` to copy it to a USB drive instead. Then extract it to `%USERPROFILE%\mcfg` on the target.
   - When building on the target itself, use `-Delivery local` without `-SshTarget`. This installs the verified bundle under `%USERPROFILE%\mcfg` and retains the old directory as `mcfg.previous-*`. Treat backups as sensitive if the bundle includes private keys.
   - If `Z:` is slow or disconnected, pass `-Offline` to skip every external source without probing it. `-AllowPartial` checks folders first and can still stall when a share appears reachable. **Do not reset using a partial bundle.** Reconnect the share and rebuild without either option to restore the missing files.
   - SSH asks for the Windows account's password twice. A Windows Hello PIN doesn't work over SSH.
   - Read the application list in the build review: selecting an application accepts its license.
    - `-BeforeExport` allows a bundle without this machine's saved keys, for exporting them (step 1). Such a bundle can't restore them.
    - `-Export` does not require the current computer name to match the profile, so it can save keys before a rebuild that will use a different hostname. Apply, audit and dry-run still enforce the profile hostname.
   - The bundle lands in `%USERPROFILE%\mcfg`, and the delivery prints the remote `-Apply` and `-Audit` commands.

6. **Bootstrap the target** (installs Python when it's missing; no administrator rights needed).

   ```powershell
   powershell -NoProfile -ExecutionPolicy RemoteSigned -File mcfg\configuremachine.ps1 -Profile <profile> -Bootstrap
   ```

7. **Review the dry run.** It changes nothing and lists what will run, in order.

   ```powershell
   powershell -NoProfile -ExecutionPolicy RemoteSigned -File mcfg\configuremachine.ps1 -Profile <profile> -DryRun
   ```

8. **Apply, at the machine's desktop.** Pins, the stored SMB credential and the 1Password app's approval need a desktop session. Start it, answer the questions, and leave when it prints "No more input needed; you can leave."
   - **One approval:** Windows asks for UAC once, at the start. If you decline, administrator steps are SKIPPED.
   - **While you're there:** OneDrive conflicts, the SSH passphrase, 1Password, and WireGuard when nothing was exported. After that nothing waits for input; what it couldn't do is listed under **Left for you**.
   - **While you're away:** machine-wide installers use the one approval, and each install is stopped at its time limit (45 minutes unless the catalog says otherwise). An installer that still shows UAC fails after about 2 minutes and the run goes on: mark it `elevated_install: true` and apply again.
   - After initial setup, open a new PowerShell window and run [mcfg status](features/mcfg.md). Use `mcfg apply` for remaining desktop work after an SSH run, or `mcfg apply -Full` to revalidate everything.

   ```powershell
   powershell -NoProfile -ExecutionPolicy RemoteSigned -File mcfg\configuremachine.ps1 -Profile <profile> -Apply
   ```

   - **OneDrive:** it's uninstalled and its sync blocked. Then your user folders go back to their standard places (`%USERPROFILE%\Desktop`, `Documents`, `Pictures`…), and anything else left in OneDrive folders is archived in `%USERPROFILE%\OneDriveOld`. If a file exists in both places, the run asks: resolve it by hand and press Enter, or press `m` to keep the OneDrive copy in `OneDriveOld`. Sign out and back in afterwards so Explorer uses the restored folders.
   - **Other apps:** after OneDrive, the run removes the apps listed in `remove`, and, with `remove_dropped_packages`, packages MachineConfigs installed that the profile no longer selects. Software that was already there is never removed unless `remove` lists it.
   - **1Password:** the first run installs it, then waits while you open it, sign in, and turn on **Settings > Developer > Integrate with 1Password CLI**. Press Enter to continue.
   - **WireGuard:** with an exported key in the bundle it is restored without questions or server changes. Otherwise the run shows the new client public key. Register it on the server, replacing the machine's old key after a reset, then enter the `10.8.0.x/32` address. Give each machine its own key and address. Enter the address before you leave: the key is kept only once the address is saved. If you stop at the registration question after that, the next `-Apply` continues with the same key.
   - **SSH identity:** with `generate`, the run creates a key, asks for its passphrase and prints the public key. With `existing`, it imports the saved pair. Either way, `ssh-agent` then asks for the passphrase.
   - **Host keys:** talos and golth are trusted from the `ssh_known_hosts` item. A different key already on the machine is reported and never replaced.
   - **Unison hub:** after a new key, add its public key to the hub's `authorized_keys` (`golth`). Your Unison profiles are copied into `%USERPROFILE%\.unison` from the build machine's `Z:\Documents\UnisonProfiles`. `unison.settings` restores an exported `%APPDATA%\unisonw\config.ini`; without one, write it by hand. Unison stays blocked until the hub login works.
   - **WSL:** when prompted, restart and sign in. Setup resumes in a terminal. If needed run `mcfg resume`. After installation run `wsl -d Ubuntu` to create a Linux username and password, then `mcfg apply -Only package.wsl-ubuntu` to verify. Open Docker once to accept its terms.
   - **Applications:** some installers and first launches ask for their own sign-in or license. Accept or skip them, then apply again. Some vendor installers have failed or installed nothing when run over SSH (Unity Hub on winvm); run `-Apply` at the desktop for them.
   - **Pins:** sign out and back in to see the taskbar and Start order. Pins you added yourself stay; remove them by hand.

9. **Check the result.**

   ```powershell
   powershell -NoProfile -ExecutionPolicy RemoteSigned -File mcfg\configuremachine.ps1 -Profile <profile> -Audit
   ```

   - Resolve everything under **Needs attention**. Exit code 0 means converged. Ubuntu for WSL stays under **Manual review**.
   - A package that is FAILED with "no program file at": if it works, correct its `verify.files` in `catalog/configs/`; otherwise reinstall it.
   - Test SSH into the machine from another computer.
   - Restart. Without signing in, check that SSH answers and the tunnel is up. Then sign in and check that `Z:` opens.

10. **Finish a first install.**
    - If the SSH key was generated, save it as in step 1 and switch the profile to `"mode": "existing"`.
    - Record what ran, on which Windows build, and the result in the test record in `docs/specs/windows-target.md`.

# LayerPerch

LayerPerch shows compatible 3D printers from Home Assistant on iPhone, iPad and Mac. It discovers printers configured through ha-bambulab, Snapmaker U1 (snapmaker_u1) and Moonraker (moonraker) when their job status is exposed.

## Connect a device

[Set up LayerPerch](https://djlsbusa.com/layerperch/support/) or [open LayerPerch in Home Assistant Marketplace](https://my.home-assistant.io/redirect/marketplace_repository/?owner=djlsb&repository=layerperch-home-assistant&category=integration). On Home Assistant 2026.11 or later, use the built-in Marketplace. An administrator approves community software and may need to connect GitHub to add a custom repository. Marketplace opens setup after installation when the integration can be loaded immediately. Follow any restart prompt.

If your Home Assistant version predates the built-in Marketplace, the [setup guide](https://djlsbusa.com/layerperch/support/) includes a manual ZIP. Copy `custom_components/printer_pair_monitor` into the Home Assistant configuration directory and restart.

In **Settings → Devices & services → Add integration**, select **LayerPerch**. Create one entry per viewing device. For the nickname, enter a label such as **My iPhone** or **Workshop iPad**. Paste the private HTTPS link shown by Home Assistant into the app. **Configure** displays the same link later. A device link can read automatically discovered printers and their available cameras. Remove its entry to revoke it. An already opened HLS session expires according to the Home Assistant stream lifecycle.

For another printer integration, open the LayerPerch viewing device entry and choose **Add printer**. Select the job status entity. You can also select the current task name, progress (0–100), remaining time (duration or finish timestamp), a printer camera or image, and a binary error sensor. Manual selections are shared with that viewing device. A template sensor can translate custom job states into values such as printing, paused, complete or idle. An on/off printing sensor also works. A printer must already expose job information to Home Assistant.

For access away from home, use Home Assistant Cloud, a reachable trusted HTTPS address, or a VPN that can reach the trusted internal HTTPS address. The server must have access to the printers. LayerPerch 0.2.1 can return a temporary Home Assistant camera or image proxy link for the selected printer. An issued camera link lasts until Home Assistant rotates its camera access token. Task name display is optional on each viewing device. When the printer supplies only a filename, the app shows the printer name alone. Camera models and configuration determine whether a printer supplies HLS video or periodically refreshed stills.

## Background delivery

For an operator-enrolled viewer, Home Assistant sends selected printers’ progress through Apple Push Notification service. The companion checks every 30 seconds and refreshes an unchanged active reading after one minute. iOS schedules presentation on the Lock Screen. In LayerPerch build 18 and later, enabling print alerts and allowing system notifications also enrolls that device for individual start, pause and finish notifications, including when its Live Activity has been dismissed. Home Assistant stores the enrolled tokens and checkpoints. The operator keeps the signing key on its provider.

With companion 0.2.12 and iPhone build 26 or later, alerts can include the slicer task name and the printer’s reported pause reason or error code. Home Assistant remembers the active task for its finish alert and encrypts these details for the paired viewer before sending them. Printers that omit a title or cause still get the basic event alert.

An administrator can run **LayerPerch: Check Live Activity delivery** to see the token registration and most recent Apple acceptance. **Test a printer notification** sends a labeled test to that phone while existing jobs continue.

### Print-finished alerts while LayerPerch is closed

[Import the print-finished automation](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fdjlsb%2Flayerperch-home-assistant%2Fblob%2Fmain%2Fblueprints%2Fprint_finished.yaml), select the printers’ job-status sensors and the receiving device, then save. Alerts arrive through the Home Assistant Companion App on that device. Its system notification permission must be enabled. A sensor must report a distinct successful finish. An idle-only or binary sensor cannot confirm that a job succeeded.

In the viewing device’s **Configure** form, enable **Send encrypted camera photos to this device’s Live Activities** to include small stills in managed updates. This is off by default and requires iOS app build 19 or later to display them. Home Assistant samples active cameras about once a minute. Each changed image and its receipt time are encrypted locally using a key derived from the private viewing link. The delivery service and Apple carry the encrypted thumbnail. The phone shows the receipt time for the displayed image. iOS schedules delivery.

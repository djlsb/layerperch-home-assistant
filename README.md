# LayerPerch

LayerPerch connects the LayerPerch: 3D Printer Monitor app to Bambu printers already configured through [ha-bambulab](https://github.com/greghesp/ha-bambulab). It provides print status and supported chamber cameras on iPhone, iPad and Mac.

## Connect a device

[Set up LayerPerch](https://djlsbusa.com/layerperch/support/) or [open LayerPerch in Home Assistant Marketplace](https://my.home-assistant.io/redirect/marketplace_repository/?owner=djlsb01&repository=layerperch-home-assistant&category=integration). On Home Assistant 2026.11 or later, use the built-in Marketplace. An administrator approves community software and may need to connect GitHub to add a custom repository. Marketplace opens setup after installation when the integration can be loaded immediately. Follow any restart prompt.

On Home Assistant 2026.4 through 2026.10 with HACS installed, open [LayerPerch in HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=djlsb01&repository=layerperch-home-assistant&category=integration) or add `https://github.com/djlsb01/layerperch-home-assistant` under **HACS → Custom repositories**, choose **Integration**, download the companion and restart. For manual installation, download the ZIP from the setup guide, copy `custom_components/printer_pair_monitor` into the Home Assistant configuration directory and restart.

In **Settings → Devices & services → Add integration**, select **LayerPerch**. Create one entry per viewing device. Paste the private HTTPS link shown by Home Assistant into the app. **Configure** displays the same link later. A device link can read all configured Bambu printers and available chamber cameras. Remove its entry to revoke it. An already opened HLS session expires according to the Home Assistant stream lifecycle.

For access away from home, use Home Assistant Cloud, a reachable trusted HTTPS address, or a VPN that can reach the trusted internal HTTPS address. The server must have access to the printers. Camera models and configuration determine whether a printer supplies HLS video or periodically refreshed stills.

## Background delivery

Optional operator-managed delivery is in staging. An explicitly enrolled entry stores its device's selected printers, activity tokens and delivery checkpoint. The operator keeps the Apple signing key on its provider. The default connection refreshes while the app is open.

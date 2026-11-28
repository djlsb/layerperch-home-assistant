from urllib.parse import urlsplit

import voluptuous as vol
from homeassistant.helpers import selector
from homeassistant import config_entries
from homeassistant.components import webhook
from homeassistant.core import callback
from homeassistant.helpers.network import NoURLAvailableError, get_url

from . import DOMAIN


def device_link(hass, hook):
    try:
        base = get_url(hass, require_ssl=True, allow_internal=False, prefer_cloud=True)
        guidance = "To check access away from home, turn off Wi-Fi on your phone, open LayerPerch, and check for a fresh status and camera timestamp."
    except NoURLAvailableError:
        try:
            base = get_url(hass, require_ssl=True, allow_external=False, allow_cloud=False)
        except NoURLAvailableError:
            return "", "Enable Home Assistant Cloud remote access or configure a trusted HTTPS address, then reopen Configure."
        guidance = "This link uses your internal Home Assistant address. Away from home, connect your VPN first, or enable Home Assistant Cloud remote access and pair using the new link."
    return base.rstrip("/") + "/api/webhook/" + hook, guidance


class PairFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        if user_input is not None:
            hook = webhook.async_generate_id()
            link, guidance = device_link(self.hass, hook)
            return self.async_create_entry(title=user_input["device"].strip() or "LayerPerch",
                                          data={"hook": hook},
                                          description="device_ready" if link else "https_needed",
                                          description_placeholders={"link": link, "guidance": guidance})
        return self.async_show_form(step_id="user", data_schema=vol.Schema({vol.Required("device"): str}))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return DeviceLink()


class DeviceLink(config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        errors = {}
        if user_input is not None:
            endpoint = user_input.get("delivery_url", "").strip()
            grant = user_input.get("delivery_grant", "").strip()
            if not endpoint and not grant:
                return self.async_create_entry(title="", data={})
            parts = urlsplit(endpoint)
            if (parts.scheme == "https" and parts.hostname and not parts.username and not parts.password
                    and not parts.query and not parts.fragment and parts.path == "/v1/activity" and len(grant) >= 32):
                return self.async_create_entry(title="", data={"delivery_url": endpoint, "delivery_grant": grant})
            errors["base"] = "invalid_delivery"
        link, guidance = device_link(self.hass, self.config_entry.data["hook"])
        return self.async_show_form(step_id="init", data_schema=vol.Schema({
            vol.Optional("delivery_url", default=self.config_entry.options.get("delivery_url", "")): str,
            vol.Optional("delivery_grant", default=self.config_entry.options.get("delivery_grant", "")): selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
        }), errors=errors, description_placeholders={"link": link, "guidance": guidance})

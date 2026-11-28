from urllib.parse import urlsplit

import voluptuous as vol
from homeassistant.helpers import selector, entity_registry as er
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
        return self.async_show_form(step_id="user", data_schema=vol.Schema({vol.Required("device", default="My viewing device"): str}))

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry):
        return {"printer": PrinterMapping}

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
                return self.async_create_entry(title="", data={"delivery_url": endpoint, "delivery_grant": grant,
                    "encrypted_previews": user_input.get("encrypted_previews", False)})
            errors["base"] = "invalid_delivery"
        link, guidance = device_link(self.hass, self.config_entry.data["hook"])
        return self.async_show_form(step_id="init", data_schema=vol.Schema({
            vol.Optional("encrypted_previews", default=self.config_entry.options.get("encrypted_previews", False)): bool,
            vol.Optional("delivery_url", default=self.config_entry.options.get("delivery_url", "")): str,
            vol.Optional("delivery_grant", default=self.config_entry.options.get("delivery_grant", "")): selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
        }), errors=errors, description_placeholders={"link": link, "guidance": guidance})


class PrinterMapping(config_entries.ConfigSubentryFlow):
    async def async_step_user(self, user_input=None):
        if user_input is not None:
            registry = er.async_get(self.hass)
            fields = {}
            for key, eid in user_input.items():
                if key != "name" and eid:
                    item = registry.async_get(eid)
                    fields[key] = item.id if item else eid
            if any(sub.unique_id == fields["status"] for sub in self._get_entry().subentries.values()):
                return self.async_abort(reason="already_mapped")
            return self.async_create_entry(title=user_input["name"].strip() or "Printer",
                                          data=fields, unique_id=fields["status"])

        def entity(*domains):
            return selector.EntitySelector(selector.EntitySelectorConfig(domain=list(domains)))

        return self.async_show_form(step_id="user", data_schema=vol.Schema({
            vol.Required("name"): str,
            vol.Required("status"): entity("sensor", "binary_sensor", "input_select", "input_boolean", "input_text"),
            vol.Optional("task"): entity("sensor", "input_text"),
            vol.Optional("progress"): entity("sensor", "number", "input_number"),
            vol.Optional("remaining"): entity("sensor"),
            vol.Optional("camera"): entity("camera", "image"),
            vol.Optional("error"): entity("binary_sensor", "input_boolean"),
        }))

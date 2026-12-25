import json
import os
import websocket
from rooms import compare_with_notion
from devices import compare_devices_with_notion
from device_details import sync_device_details
from device_inventory import sync_inventory
from integrations import sync_integrations
from device_integrations import sync_device_integrations
from ha_links import sync_ha_links
from ha_labels import sync_labels
from sync_status import monitored
from automation_audit import audit
from automation_sync import sync as sync_automations
from helper_sync import sync as sync_functions

COMMANDS = (
    ("Etagen", "config/floor_registry/list"),
    ("Bereiche", "config/area_registry/list"),
    ("Geraeteregistrierungen", "config/device_registry/list"),
    ("Entitaetsregistrierungen", "config/entity_registry/list"),
    ("Integrationseintraege", "config_entries/get"),
    ("Labels", "config/label_registry/list"),
)

def main():
    ws = None
    try:
        ws = websocket.create_connection(
            "ws://supervisor/core/websocket", timeout=20,
            suppress_origin=True,
        )
        if json.loads(ws.recv()).get("type") != "auth_required":
            raise RuntimeError("unexpected_auth")
        ws.send(json.dumps({
            "type": "auth",
            "access_token": os.environ["SUPERVISOR_TOKEN"],
        }))
        if json.loads(ws.recv()).get("type") != "auth_ok":
            raise RuntimeError("authentication_failed")

        print("HA-Leseprobe: verbunden.")
        ok = True
        registries = {}
        for i, (name, command) in enumerate(COMMANDS, 1):
            ws.send(json.dumps({"id": i, "type": command}))
            result = json.loads(ws.recv())
            data = result.get("result")
            if (result.get("id") != i or result.get("success") is not True
                    or not isinstance(data, list)):
                print(f"{name}: Abruf fehlgeschlagen.")
                ok = False
                continue
            registries[command] = data
            print(f"{name}: {len(data)}")

        print("Leseprobe erfolgreich." if ok else "Leseprobe unvollstaendig.")
        if not ok:
            return 1
        areas_ok = compare_with_notion(registries["config/floor_registry/list"],
                                       registries["config/area_registry/list"])
        stock_status, membership_verified = sync_inventory(
            registries["config/device_registry/list"], registries["config_entries/get"],
            registries["config/area_registry/list"]) if not areas_ok else (1, False)
        devices_ok = compare_devices_with_notion(registries["config/device_registry/list"],
                                                 registries["config_entries/get"],
                                                 missing_managed=membership_verified)
        details_ok = sync_device_details(registries["config/device_registry/list"],
                                         registries["config_entries/get"],
                                         registries["config/area_registry/list"]) if not areas_ok else 1
        integrations_ok = sync_integrations(registries["config_entries/get"])
        if stock_status or integrations_ok:
            print("Geraete-Integrationen: wegen fehlgeschlagenem Bestandsabgleich uebersprungen.")
            relations_ok = 1
        else:
            relations_ok = sync_device_integrations(registries["config/device_registry/list"],
                                                    registries["config_entries/get"])
        if areas_ok or stock_status or devices_ok or details_ok or integrations_ok or relations_ok:
            print("HA-Links: wegen fehlgeschlagenem vorherigen Abgleich uebersprungen.")
            links_ok = 1
        else:
            links_ok = sync_ha_links(registries["config/area_registry/list"],
                                     registries["config/device_registry/list"],
                                     registries["config_entries/get"])
        def synchronize(registry, active, configs):
            auto_ok = sync_automations(registry, active, configs, registries["config/entity_registry/list"],
                registries["config/device_registry/list"], registries["config/area_registry/list"])
            function_ok = sync_functions(ws, registries["config/entity_registry/list"], configs)
            return max(auto_ok, function_ok)
        automation_ok = audit(ws, registries["config/entity_registry/list"], len(COMMANDS) + 1,
                              synchronize=synchronize)
        if areas_ok or stock_status or devices_ok:
            print("HA-Labels: wegen fehlgeschlagenem Bestandsabgleich uebersprungen.")
            labels_ok = 1
        else:
            labels_ok = sync_labels(registries["config/area_registry/list"],
                                    registries["config/device_registry/list"],
                                    registries["config_entries/get"],
                                    registries["config/label_registry/list"])
        return max(areas_ok, stock_status, devices_ok, details_ok, integrations_ok, relations_ok, links_ok, automation_ok, labels_ok)
    except Exception as exc:
        print(f"Leseprobe abgebrochen: {type(exc).__name__}")
        return 1
    finally:
        if ws is not None:
            ws.close()

if __name__ == "__main__":
    raise SystemExit(monitored(main))

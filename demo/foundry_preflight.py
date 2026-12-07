"""Read-only Azure quota preflight for the optional Foundry model deployment."""
import argparse
import json
import os
import urllib.parse

from labkit import LabError, Runner


MODEL_FORMAT = "OpenAI"
MODEL_NAME_DEFAULT = "gpt-4o-mini"
MODEL_VERSION_DEFAULT = "2024-07-18"
SKU_DEFAULT = "GlobalStandard"
CAPACITY_DEFAULT = 1
MAX_CAPACITY = 10


def check_model_capacity(runner, subscription, location, env=None):
    env = os.environ if env is None else env
    if env.get("KATA_ENABLE_FOUNDRY", "").lower() != "true":
        print("Foundry is disabled; model quota preflight skipped.")
        return None
    if not subscription or not location:
        raise LabError("Foundry quota preflight requires the selected subscription and Azure region.")

    model_name = env.get("KATA_FOUNDRY_MODEL") or MODEL_NAME_DEFAULT
    model_version = env.get("KATA_FOUNDRY_MODEL_VERSION") or MODEL_VERSION_DEFAULT
    sku_name = env.get("KATA_FOUNDRY_SKU") or SKU_DEFAULT
    capacity_text = env.get("KATA_FOUNDRY_CAPACITY") or str(CAPACITY_DEFAULT)
    if sku_name != SKU_DEFAULT:
        raise LabError(f"Foundry preflight supports {SKU_DEFAULT} only; requested {sku_name}.")
    try:
        capacity = int(capacity_text)
    except ValueError as error:
        raise LabError("KATA_FOUNDRY_CAPACITY must be an integer from 1 to 10.") from error
    if not 1 <= capacity <= MAX_CAPACITY:
        raise LabError("KATA_FOUNDRY_CAPACITY must be an integer from 1 to 10.")

    query = urllib.parse.urlencode({
        "api-version": "2024-10-01",
        "modelFormat": MODEL_FORMAT,
        "modelName": model_name,
        "modelVersion": model_version,
        "skuName": sku_name,
    })
    url = (f"https://management.azure.com/subscriptions/{urllib.parse.quote(subscription, safe='')}"
           f"/providers/Microsoft.CognitiveServices/locations/{urllib.parse.quote(location, safe='')}"
           f"/modelCapacities?{query}")
    result = runner.run([
        "az", "rest", "--method", "GET", "--url", url, "--subscription", subscription, "--only-show-errors",
    ], timeout=60)
    try:
        response = json.loads(result.stdout)
        records = response["value"]
    except (KeyError, TypeError, ValueError) as error:
        raise LabError("Foundry quota API returned an invalid response.") from error
    if not isinstance(records, list):
        raise LabError("Foundry quota API returned an invalid response.")
    capacities = []
    for record in records:
        properties = record.get("properties", record) if isinstance(record, dict) else {}
        model = properties.get("model", {}) if isinstance(properties, dict) else {}
        if (isinstance(model, dict) and model.get("format") == MODEL_FORMAT and
                model.get("name") == model_name and model.get("version") == model_version and
                properties.get("skuName") == sku_name):
            available = properties.get("availableCapacity")
            if isinstance(available, int) and not isinstance(available, bool) and available >= 0:
                capacities.append(available)
    if not capacities:
        raise LabError(f"No {sku_name} capacity was returned for {model_name} {model_version} in {location}.")
    available = max(capacities)
    if available < capacity:
        raise LabError(f"Foundry model quota is insufficient in {location}: requested {capacity}, available {available}.")
    print(f"Foundry quota preflight passed: {model_name} {model_version}, {location}, {sku_name}, "
          f"requested={capacity}, available={available}. Availability can change before deployment.")
    return available


def main(argv=None, runner=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subscription", default="")
    parser.add_argument("--location", default="")
    args = parser.parse_args(argv)
    try:
        check_model_capacity(runner or Runner(), args.subscription, args.location)
    except LabError as error:
        parser.exit(1, f"ERROR: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

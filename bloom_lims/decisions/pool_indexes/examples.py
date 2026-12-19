"""Exercise the packaged JDM on its local review examples when authorized."""

import argparse
import json
from importlib import resources

from .model import load_model


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rule-key", required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--profile", required=True)
    args = parser.parse_args()
    spec, model = load_model(args.rule_key, args.release, args.profile)
    folder = resources.files(__package__).joinpath("releases", args.release)
    cases = json.loads(folder.joinpath("examples.json").read_bytes())["scenarios"]
    observations = []
    for case in cases:
        result = model.evaluate(case["input"])["result"]
        findings = [
            {"code": row["code"], "library_euids": row["library_euids"]}
            for row in result["findings"]
        ]
        observed = {
            "outcome": result["outcome"],
            "disposition": result["disposition"],
            "findings": findings,
        }
        observations.append(
            {
                "case": case["name"],
                "passed": observed == case["expected"],
                "expected": case["expected"],
                "observed": result,
            }
        )
    passed = sum(row["passed"] for row in observations)
    print(
        json.dumps(
            {
                "rule_pin": spec["rule_pin"],
                "jdm_sha256": spec["jdm_sha256"],
                "zen_engine_version": spec["zen_engine_version"],
                "passed": passed,
                "total": len(observations),
                "observations": observations,
            },
            indent=2,
        )
    )
    return int(passed != len(observations))


if __name__ == "__main__":
    raise SystemExit(main())

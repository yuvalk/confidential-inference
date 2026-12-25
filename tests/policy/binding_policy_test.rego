package policy

import rego.v1

# Tests for platform-requests/trustee/trustee-0.12.0-workload-binding.patch,
# evaluated against the resource policy rendered from the patched chart with
# confidentialGuestBindings = {"rhoai-qwen-secrets": {tee: snp,
# launchMeasurement: "aa", initData: "bb"}}.

affirming := {"executables": 3, "configuration": 2, "hardware": 2}

guest(measurement, init_data, gpu_ok) := {
	"submods": {
		"cpu0": {
			"ear.status": "affirming",
			"ear.trustworthiness-vector": affirming,
			"ear.veraison.annotated-evidence": {
				"init_data": init_data,
				"snp": {"measurement": measurement, "policy_debug_allowed": false, "policy_migrate_ma": false},
			},
		},
		"gpu0": {
			"ear.status": "affirming",
			"ear.trustworthiness-vector": affirming,
			"ear.veraison.annotated-evidence": {"nvidia": {
				"x-nvidia-overall-att-result": gpu_ok, "secboot": true, "dbgstat": "disabled", "measres": "success",
			}},
		},
	},
}

model := ["default", "rhoai-qwen-secrets", "model-key"]

generic := ["default", "kbsres1", "key3"]

test_approved_guest_gets_model_key if {
	allow with input as guest("aa", "bb", true) with data["resource-path"] as model
}

test_unapproved_measurement_denied if {
	not allow with input as guest("zz", "bb", true) with data["resource-path"] as model
}

test_unapproved_initdata_denied if {
	not allow with input as guest("aa", "cc", true) with data["resource-path"] as model
}

test_gpu_attestation_required if {
	not allow with input as guest("aa", "bb", false) with data["resource-path"] as model
}

test_generic_resources_unchanged_for_other_affirming_guests if {
	allow with input as guest("zz", "cc", true) with data["resource-path"] as generic
}

test_non_affirming_guest_denied if {
	bad := json.patch(guest("aa", "bb", true), [{"op": "replace", "path": "/submods/cpu0/ear.trustworthiness-vector/executables", "value": 33}])
	not allow with input as bad with data["resource-path"] as model
}

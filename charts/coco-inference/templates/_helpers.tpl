{{- define "coco-inference.qwen" -}}{{- toJson (index .Values "confidential-qwen") -}}{{- end -}}
{{- define "coco-inference.publisher" -}}{{- toJson (index .Values "model-publisher") -}}{{- end -}}
{{- define "coco-inference.serving" -}}{{- toJson (index .Values "rhoai-serving") -}}{{- end -}}

{{/* Render-time validation. Failing here stops Argo CD before any resource is
     applied and stops the local render used for review. */}}
{{- define "coco-inference.validate" -}}
{{- $qwen := include "coco-inference.qwen" . | fromJson -}}
{{- $publisher := include "coco-inference.publisher" . | fromJson -}}
{{- $serving := include "coco-inference.serving" . | fromJson -}}
{{- $ns := .Values.namespaces -}}
{{- if ne $qwen.namespace $ns.workload -}}{{- fail "confidential-qwen.namespace must equal namespaces.workload" -}}{{- end -}}
{{- if ne $publisher.namespace $ns.publisher -}}{{- fail "model-publisher.namespace must equal namespaces.publisher" -}}{{- end -}}
{{- if ne $serving.checkNamespace $ns.workload -}}{{- fail "rhoai-serving.checkNamespace must equal namespaces.workload" -}}{{- end -}}
{{- range $reserved := list "trustee-operator-system" "openshift-sandboxed-containers-operator" "vault" "external-secrets" "imperative" "nvidia-gpu-operator" "openshift-storage" "openshift-gitops" "vp-gitops" "openshift-operators" "default" -}}
{{- if or (eq $ns.workload $reserved) (eq $ns.publisher $reserved) -}}
{{- fail (printf "namespace %s belongs to the CoCo platform and cannot be used by Inference" $reserved) -}}
{{- end -}}
{{- end -}}
{{- if $qwen.enabled -}}
{{- if not $qwen.guest.initdata -}}{{- fail "confidential-qwen.guest.initdata is required: generate it with scripts/prepare/measure.sh" -}}{{- end -}}
{{- if not (regexMatch "@sha256:[0-9a-f]{64}$" ($qwen.images.initializer | default "")) -}}{{- fail "confidential-qwen.images.initializer must be an immutable @sha256 digest" -}}{{- end -}}
{{- if not $qwen.storage.className -}}{{- fail "confidential-qwen.storage.className is required (CoCo-supplied storage class)" -}}{{- end -}}
{{- if ne $qwen.distribution.backend "http" -}}{{- fail "The pilot supports distribution.backend=http only; S3/ODF is deferred" -}}{{- end -}}
{{- end -}}
{{- end -}}

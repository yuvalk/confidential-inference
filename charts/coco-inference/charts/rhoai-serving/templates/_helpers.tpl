{{/* Argo sync options. RHOAI operator objects are retained when the Inference
     Application is removed or the mode changes, so removal never deletes the
     KServe CRDs or a DataScienceCluster that other workloads may use. */}}
{{- define "rhoai-serving.syncOptions" -}}
{{- $root := index . 0 -}}
{{- $options := list -}}
{{- if index . 1 }}{{ $options = append $options (index . 1) }}{{ end -}}
{{- if $root.Values.retainOnRemoval }}{{ $options = concat $options (list "Prune=false" "Delete=false") }}{{ end -}}
{{- join "," $options -}}
{{- end -}}

{{- define "rhoai-serving.validate" -}}
{{- if not (has .Values.mode (list "managed" "existing")) -}}
{{- fail "rhoai-serving.mode must be managed or existing" -}}
{{- end -}}
{{- if and (eq .Values.mode "existing") (not .Values.existing.allowedCSVs) -}}
{{- fail "rhoai-serving.existing.allowedCSVs must list at least one compatible RHOAI CSV" -}}
{{- end -}}
{{- end -}}

{{/*
D-OPSC-1 (#125 T-013): Pod Security `restricted` contexts for operator-rendered pods. The operators
expose these through their CRs (Strimzi `template.*`, Flink `podTemplate`); on 2026-12-04 the live
Kafka, entity-operator and Flink pods had no container securityContext (runAsNonRoot and seccomp
unset, privilege escalation allowed, default capabilities). The images already run as non-root
numeric users (Strimzi 1001 with gid 0, beluga-flink 9999) and use no capabilities, so these fields
do not change the runtime user.

`beluga.strimziPodSecurityContext`: fsGroup 0 is Strimzi's own default for pods with persistent
storage (the Kafka data PVC is group-0 writable). Setting template.pod.securityContext replaces that
default, so it is restated here; the entity operator has no PVC and is unaffected by it.
*/}}
{{- define "beluga.strimziPodSecurityContext" -}}
runAsNonRoot: true
fsGroup: 0
seccompProfile:
  type: RuntimeDefault
{{- end }}

{{/*
`beluga.restrictedContainerSecurityContext`: the four Pod Security `restricted` container fields.
Pass `true` to add readOnlyRootFilesystem; do so only where the live pod writes no file to its root
filesystem.
*/}}
{{- define "beluga.restrictedContainerSecurityContext" -}}
runAsNonRoot: true
allowPrivilegeEscalation: false
{{- if . }}
readOnlyRootFilesystem: true
{{- end }}
capabilities:
  drop: ["ALL"]
seccompProfile:
  type: RuntimeDefault
{{- end }}

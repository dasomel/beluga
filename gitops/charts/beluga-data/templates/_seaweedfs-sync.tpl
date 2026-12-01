{{/*
D-FSYNC-4 (#412) init containers, shared by every SeaweedFS StatefulSet in this chart (the primary
and the D-DR-2 backup copy) so both render byte-identical commands. The rationale and the scratch
evidence are in 01-seaweedfs.yaml next to the include. Both mount the volume named seaweedfs-data.
*/}}
{{- define "beluga-data.seaweedfs.syncInitContainers" -}}
- name: sync-data-dir
  image: {{ .Values.seaweedfs.image }}
  resources:
    requests:
      ephemeral-storage: 8Mi
    limits:
      ephemeral-storage: 64Mi
  securityContext:
    runAsNonRoot: false
    runAsUser: 0
    allowPrivilegeEscalation: false
    readOnlyRootFilesystem: true
    seccompProfile:
      type: RuntimeDefault
    capabilities:
      drop: ["ALL"]
  command:
    - sh
    - -c
    {{- if .Values.seaweedfs.syncWrites }}
    - 'set -eu; chattr +S /data; lsattr -d /data | awk "\$1 ~ /S/ { ok = 1 } END { exit !ok }"'
    {{- else }}
    - 'chattr -S /data 2>/dev/null || echo "sync attribute not cleared (unsupported filesystem)"'
    {{- end }}
  volumeMounts:
    - name: seaweedfs-data
      mountPath: /data
- name: sync-data-files
  image: {{ .Values.seaweedfs.image }}
  resources:
    requests:
      ephemeral-storage: 8Mi
    limits:
      ephemeral-storage: 64Mi
  securityContext:
    runAsNonRoot: true
    runAsUser: 1000
    runAsGroup: 1000
    allowPrivilegeEscalation: false
    readOnlyRootFilesystem: true
    seccompProfile:
      type: RuntimeDefault
    capabilities:
      drop: ["ALL"]
  command:
    - sh
    - -c
    {{- if .Values.seaweedfs.syncWrites }}
    - 'set -eu; find /data -mindepth 1 -path /data/lost+found -prune -o \( -type f -o -type d \) -exec chattr +S {} +; foreign=$(find /data -mindepth 1 -path /data/lost+found -prune -o \( -type f -o -type d \) ! -user 1000 -print); [ -z "$foreign" ]; total=$(find /data -mindepth 1 -path /data/lost+found -prune -o \( -type f -o -type d \) -print | wc -l); flagged=$(find /data -mindepth 1 -path /data/lost+found -prune -o \( -type f -o -type d \) -exec lsattr -d {} + | awk "\$1 ~ /S/" | wc -l); [ "$total" -eq "$flagged" ]; echo "sync attribute set on $flagged/$total entries"'
    {{- else }}
    - 'find /data -mindepth 1 -path /data/lost+found -prune -o \( -type f -o -type d \) -exec chattr -S {} + 2>/dev/null || echo "sync attribute not cleared (unsupported filesystem)"'
    {{- end }}
  volumeMounts:
    - name: seaweedfs-data
      mountPath: /data
{{- end }}

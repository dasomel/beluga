{{/*
D-KTLS-5a (#6): read-only Secret volumes for the Flink SQL jobs' Kafka client on the SCRAM-over-TLS listener
(files/flink-sql/*.sql via 14-flink-jobs.yaml): the Strimzi cluster CA certificate only (not ca.p12/ca.password
from the same Secret) and the `password` key of the KafkaUser flink-sql Secret only (not sasl.jaas.config), read by
the Kafka DirectoryConfigProvider. Rendered only with strimzi.scramTlsListener.enabled.

05-flink-operator.yaml includes this list twice: in the top-level podTemplate (JobManager and TaskManagers) and,
at the same leading indexes, in jobManager.podTemplate. The operator merges the role template into the top-level
one array element by element (FlinkUtils.mergePodTemplates, kubernetes.operator.pod-template.merge-arrays-by-name
unset), so a different JobManager list would deep-merge two volume sources into one entry. The JobManager list is
this list followed by its own volumes (ha-handle-guard), which the merge appends after these.
*/}}
{{- define "beluga-data.flinkKafkaClientVolumes" -}}
- name: kafka-ca
  secret:
    secretName: beluga-kafka-cluster-ca-cert
    items:
      - key: ca.crt
        path: ca.crt
- name: kafka-user
  secret:
    secretName: flink-sql
    # Optional: until the User Operator has created the Secret (or if the KafkaUser is broken), the JobManager
    # and TaskManagers still start and the 9092 jobs keep running; only a job on 9095 needs the file and fails
    # its Kafka login without it. The kubelet fills the volume once the Secret exists.
    optional: true
    items:
      - key: password
        path: password
{{- end }}

"""Long-running consumers of the internal CA and of internal leaf certificates (#47). Stdlib only.

One list for the alert contract (scripts/ci/alerting_rule_contract.py) and the live check
(scripts/ops/ca_trust_freshness.py). Job/DAG pods are left out: they are short-lived and read the
ConfigMap anew on every run.
"""

CA_CONFIGMAP = 'beluga-internal-ca'
POD_HASH = '[bcdfghjklmnpqrstvwxz2456789]+-[a-z0-9]+'

# (namespace, Deployment, container). How each one reads the CA (all only at process or pod start):
#   keycloak            --truststore-paths, built at server start
#   apisix              ssl_trusted_certificate, loaded with the nginx configuration
#   grafana             SSL_CERT_FILE, Go loads the root pool once per process
#   manager-domain-api  NODE_EXTRA_CA_CERTS, Node reads it once at process start
#   lakekeeper          SSL_CERT_FILE, roots loaded by the server process (upstream source not read)
#   airflow-webserver   init container build-ca-bundle copies the CA into an emptyDir
#   superset            init container build-ca-bundle copies the CA into an emptyDir
#   trino-coordinator   init container build-truststore (keytool) writes a PKCS12 in an emptyDir
#   openmetadata        init container keytool truststore; rendered only with openmetadata.enabled
CA_CONSUMERS = (
    ('iam', 'keycloak', 'keycloak'),
    ('platform-system', 'apisix', 'apisix'),
    ('platform-system', 'grafana', 'grafana'),
    ('platform-system', 'manager-domain-api', 'domain-api'),
    ('lakehouse', 'lakekeeper', 'lakekeeper'),
    ('orchestration', 'airflow-webserver', 'airflow'),
    ('analytics', 'superset', 'superset'),
    ('analytics', 'trino-coordinator', 'trino'),
    ('governance', 'openmetadata', 'openmetadata'),
)
# Which container READS the CA: the init container below, or else the selected main container itself.
# tests/52 judges that container's start time; check-alerting-pipeline.py requires it to mount the CA.
# Not detected: a sidecar that uses the CA only through an init-built emptyDir (none today).
CA_INIT_READERS = {
    'airflow-webserver': 'build-ca-bundle',
    'superset': 'build-ca-bundle',
    'trino-coordinator': 'build-truststore',
    'openmetadata': 'build-truststore',
}
# Deployments a default install does not render.
OPTIONAL_CA_CONSUMERS = ('openmetadata',)

# (namespace, Deployment, container, Certificate) for leaves read only at start-up.
# OpenLDAP: slapd loads the files named in cn=config at start (openldap.yaml postStart converge).
# Not listed: APISIX gateway leaf (ApisixTls pushes it at run time), Keycloak (no server TLS),
# Trino coordinator keystore (start-up-only reading is not provable from this repository).
LEAF_CONSUMERS = (
    ('iam', 'openldap', 'openldap', 'openldap-tls'),
)

# (namespace, Secret, workload) that mount a leaf issued by the internal CA and need no alert selector.
LEAF_EXEMPT = (
    ('analytics', 'trino-coordinator-tls-secret', 'trino-coordinator'),  # start-up-only reading not provable
)

# Namespaces the Sync hook internal-ca-distribution writes the ConfigMap to.
CA_CONFIGMAP_NAMESPACES = ('iam', 'analytics', 'orchestration', 'lakehouse', 'platform-system', 'governance')


def pod_regex(workload):
    return f'{workload}-{POD_HASH}'


def start_selector(namespace, workload, container):
    return (f'container_start_time_seconds{{job="kubelet-resource",namespace="{namespace}",'
            f'container="{container}",pod=~"{pod_regex(workload)}"}}')

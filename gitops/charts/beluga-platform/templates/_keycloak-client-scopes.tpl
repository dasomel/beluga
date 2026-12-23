{{/*
#3: the realm client scopes, one definition for the realm import and the keycloak-clients Job.
mustFromJson makes an invalid file fail the render instead of reaching Keycloak.
*/}}
{{- define "beluga.keycloakClientScopes" -}}
{{- required "files/keycloak-client-scopes.json is missing or empty" (.Files.Get "files/keycloak-client-scopes.json") | mustFromJson | toJson -}}
{{- end }}

{{/* The chart name, possibly overridden. */}}
{{- define "mcp-atlas.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/* The full name of the release's objects. */}}
{{- define "mcp-atlas.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/* The health Service's name, within the 63 characters a Service name may have. */}}
{{- define "mcp-atlas.healthName" -}}
{{- printf "%s-health" (include "mcp-atlas.fullname" . | trunc 56 | trimSuffix "-") }}
{{- end }}

{{- define "mcp-atlas.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "mcp-atlas.selectorLabels" -}}
app.kubernetes.io/name: {{ include "mcp-atlas.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "mcp-atlas.labels" -}}
helm.sh/chart: {{ include "mcp-atlas.chart" . }}
{{ include "mcp-atlas.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/* The server's pods: the release's selector labels and the server component. */}}
{{- define "mcp-atlas.serverSelectorLabels" -}}
{{ include "mcp-atlas.selectorLabels" . }}
app.kubernetes.io/component: server
{{- end }}

{{- define "mcp-atlas.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "mcp-atlas.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{- define "mcp-atlas.image" -}}
{{- $repo := .Values.image.repository }}
{{- if .Values.image.digest }}
{{- printf "%s@%s" $repo .Values.image.digest }}
{{- else }}
{{- printf "%s:%s" $repo (default .Chart.AppVersion .Values.image.tag) }}
{{- end }}
{{- end }}

{{/* True when rendering for OpenShift: set in the values, or served by the cluster. */}}
{{- define "mcp-atlas.openshift" -}}
{{- if or .Values.openshift (.Capabilities.APIVersions.Has "security.openshift.io/v1") }}true{{- end }}
{{- end }}

{{/* The built-in tools by group, as the server has them (TOOLSETS of config.py). */}}
{{- define "mcp-atlas.toolsets" -}}
{{- toJson (dict
  "search" (list "search_entities" "search_dsl" "get_catalog_overview")
  "entity" (list "get_entity" "get_entities" "get_entity_by_name" "list_catalog_tables" "describe_catalog_table" "describe_catalog_tables" "get_entity_classifications" "get_entity_audit")
  "lineage" (list "get_lineage")
  "glossary" (list "list_glossaries" "get_glossary" "get_term")
  "types" (list "list_types" "get_type")
  "relationship" (list "get_relationship")
  "admin" (list "get_server_info")) }}
{{- end }}

{{/* The groups of tools, in the order the server registers them. */}}
{{- define "mcp-atlas.toolsetOrder" -}}
{{- toJson (list "search" "entity" "lineage" "glossary" "types" "relationship" "admin") }}
{{- end }}

{{/* The built-in tools the values expose, in the server's order, as a JSON list: every group but
"relationship" when none is chosen (DEFAULT_TOOLSETS of config.py). */}}
{{- define "mcp-atlas.exposedTools" -}}
{{- $sets := include "mcp-atlas.toolsets" . | fromJson }}
{{- $order := include "mcp-atlas.toolsetOrder" . | fromJsonArray }}
{{- $groups := ternary (without $order "relationship") (.Values.server.toolsets | default list) (kindIs "invalid" .Values.server.toolsets) }}
{{- $chosen := list }}
{{- range $groups }}{{- $chosen = concat $chosen (get $sets . | default list) }}{{- end }}
{{- $chosen = concat $chosen .Values.server.tools }}
{{- $exposed := list }}
{{- range $order }}
{{- range (get $sets .) }}
{{- if and (has . $chosen) (not (has . $.Values.server.excludeTools)) }}{{- $exposed = append $exposed . }}{{- end }}
{{- end }}
{{- end }}
{{- toJson $exposed }}
{{- end }}

{{/* The transport's MCP endpoint. */}}
{{- define "mcp-atlas.endpoint" -}}
{{- ternary "/sse" "/mcp" (eq .Values.transport "sse") }}
{{- end }}

{{/*
The authentication of the server's own requests to Atlas, by identity mode: none in `jwt` (the
caller's exchanged token), kerberos in `impersonation`, atlas.auth in `service`.
*/}}
{{- define "mcp-atlas.atlasAuth" -}}
{{- $mode := .Values.atlas.identityMode }}
{{- if eq $mode "jwt" }}none{{- else if eq $mode "impersonation" }}kerberos{{- else }}{{ .Values.atlas.auth }}{{- end }}
{{- end }}
{{- define "mcp-atlas.kerberosEnabled" -}}
{{- if eq (include "mcp-atlas.atlasAuth" .) "kerberos" }}true{{- end }}
{{- end }}
{{- define "mcp-atlas.passwordEnabled" -}}
{{- if eq (include "mcp-atlas.atlasAuth" .) "basic" }}true{{- end }}
{{- end }}
{{- define "mcp-atlas.knoxEnabled" -}}
{{- if eq (include "mcp-atlas.atlasAuth" .) "knox" }}true{{- end }}
{{- end }}
{{/* Whether the pod mounts existingSecret: the identity mode needs one of its keys. */}}
{{- define "mcp-atlas.secretEnabled" -}}
{{- if or (eq .Values.atlas.identityMode "jwt") (include "mcp-atlas.passwordEnabled" .) (include "mcp-atlas.knoxEnabled" .) }}true{{- end }}
{{- end }}

{{/*
Whether an address is plain http to another host, as the server reads it: http to localhost or
to a loopback address (127.0.0.0/8, ::1) never leaves the pod.
*/}}
{{- define "mcp-atlas.plainUrls" -}}
{{- $plain := list }}
{{- range .Values.atlas.urls }}
{{- $u := urlParse . }}
{{- if eq $u.scheme "http" }}
{{- $host := $u.hostname | lower }}
{{- if not (or (eq $host "localhost") (regexMatch "^127\\.[0-9]+\\.[0-9]+\\.[0-9]+$" $host) (eq $host "::1")) }}
{{- $plain = append $plain . }}
{{- end }}
{{- end }}
{{- end }}
{{- toJson $plain }}
{{- end }}

{{/*
The TCP ports the server opens to Atlas, as a JSON list of integers: the port of each address of
atlas.urls, or of atlas.proxy when it is set (the server then connects to the proxy only), with
the scheme's port (443, 80) when the address names none. A loopback address (a sidecar) never
leaves the pod and adds none.
*/}}
{{- define "mcp-atlas.atlasEgressPorts" -}}
{{- $ports := list }}
{{- $urls := ternary (list .Values.atlas.proxy) .Values.atlas.urls (not (empty .Values.atlas.proxy)) }}
{{- range $urls }}
{{- $u := urlParse . }}
{{- $host := $u.hostname | lower }}
{{- if not (or (eq $host "localhost") (regexMatch "^127\\.[0-9]+\\.[0-9]+\\.[0-9]+$" $host) (eq $host "::1")) }}
{{- $port := regexFind "[0-9]+$" (regexFind ":[0-9]+$" $u.host) }}
{{- if not $port }}{{- $port = ternary "443" "80" (eq $u.scheme "https") }}{{- end }}
{{- $ports = append $ports (int $port) }}
{{- end }}
{{- end }}
{{- toJson ($ports | uniq) }}
{{- end }}

{{/*
The variables the chart manages, and the value that sets each: an extraEnv entry of one of them
overrides the chart's value, out of reach of the render-time checks, and NOTES warns.
*/}}
{{- define "mcp-atlas.managedEnv" -}}
{{- toJson (dict
  "MCP_TRANSPORT" "transport" "MCP_PORT" "ports.mcp" "MCP_HEALTH_PORT" "ports.health"
  "MCP_SERVER_NAME" "server.name" "MCP_TOOL_PLUGINS" "server.toolPlugins" "MCP_EXTENSIONS" "server.extensions"
  "MCP_TOOLSETS" "server.toolsets" "MCP_TOOLS" "server.tools" "MCP_EXCLUDE_TOOLS" "server.excludeTools"
  "MCP_LOG_FORMAT" "server.logFormat" "MCP_LOG_LEVEL" "server.logLevel" "MCP_AUDIT_REQUIRED" "server.auditRequired"
  "MCP_TRUSTED_PROXIES" "server.trustedProxies" "MCP_STATELESS_HTTP" "server.statelessHttp"
  "ATLAS_URL" "atlas.urls" "ATLAS_IDENTITY_MODE" "atlas.identityMode" "ATLAS_IMPERSONATION_CHECK_USER" "atlas.impersonationCheckUser" "ATLAS_AUTH" "atlas.auth"
  "ATLAS_USER" "atlas.user" "ATLAS_PASSWORD" "existingSecret" "ATLAS_PASSWORD_FILE" "existingSecret"
  "ATLAS_KNOX_TOKEN" "existingSecret" "ATLAS_KNOX_TOKEN_FILE" "existingSecret"
  "ATLAS_PRINCIPAL" "atlas.kerberos.principal" "ATLAS_KEYTAB" "atlas.kerberos.keytabSecret" "ATLAS_SPN" "atlas.kerberos.spn"
  "KRB5_CONFIG" "atlas.kerberos.krb5ConfigMap"
  "ATLAS_CLUSTERS" "atlas.clusters" "ATLAS_TABLE_TYPES" "atlas.tableTypes" "ATLAS_CATALOG_TABLE_TYPES" "atlas.catalogTableTypes" "ATLAS_CA_BUNDLE" "ca"
  "ATLAS_PROXY" "atlas.proxy" "ATLAS_TIMEOUT_SECONDS" "atlas.timeoutSeconds"
  "ATLAS_CONNECT_TIMEOUT_SECONDS" "atlas.connectTimeoutSeconds" "ATLAS_MAX_CONCURRENT_REQUESTS" "atlas.maxConcurrentRequests"
  "ATLAS_MAX_RESPONSE_BYTES" "atlas.maxResponseBytes"
  "ATLAS_TOKEN_EXCHANGE_URL" "atlas.tokenExchange.url" "ATLAS_TOKEN_EXCHANGE_CLIENT_ID" "atlas.tokenExchange.clientId"
  "ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET" "existingSecret" "ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET_FILE" "existingSecret"
  "ATLAS_TOKEN_EXCHANGE_AUDIENCE" "atlas.tokenExchange.audience" "ATLAS_TOKEN_EXCHANGE_SCOPE" "atlas.tokenExchange.scope"
  "ATLAS_TOKEN_EXCHANGE_VERIFY" "atlas.tokenExchange.verify and ca" "ATLAS_TOKEN_EXCHANGE_TIMEOUT_SECONDS" "atlas.tokenExchange.timeoutSeconds"
  "MCP_AUTH_ENABLED" "auth.enabled" "MCP_AUTH_REQUIRED" "auth.required" "MCP_JWKS_URL" "auth.jwksUrl"
  "MCP_OIDC_ISSUER" "auth.issuer" "MCP_OIDC_AUDIENCE" "auth.audience" "MCP_RESOURCE_URL" "auth.resourceUrl"
  "MCP_JWT_USER_CLAIM" "auth.userClaim" "MCP_JWT_ALGORITHMS" "auth.algorithms" "MCP_JWT_LEEWAY_SECONDS" "auth.leewaySeconds"
  "MCP_ALLOWED_HOSTS" "auth.allowedHosts"
  "MCP_CALL_TIMEOUT_SECONDS" "limits.callTimeoutSeconds" "MCP_SEARCH_LIMIT" "limits.searchLimit"
  "MCP_SEARCH_MAX_LIMIT" "limits.searchMaxLimit" "MCP_SEARCH_MAX_OFFSET" "limits.searchMaxOffset"
  "MCP_DSL_MAX_CHARS" "limits.dslMaxChars" "MCP_QUERY_MAX_CHARS" "limits.queryMaxChars"
  "MCP_LINEAGE_DEPTH" "limits.lineageDepth" "MCP_LINEAGE_MAX_DEPTH" "limits.lineageMaxDepth"
  "MCP_LINEAGE_MAX_ENTITIES" "limits.lineageMaxEntities" "MCP_MAX_RELATIONS" "limits.maxRelations"
  "MCP_AUDIT_EVENTS" "limits.auditEvents" "MCP_AUDIT_EVENTS_MAX" "limits.auditEventsMax"
  "MCP_TEXT_CHARS" "limits.textChars" "MCP_MAX_RESULT_BYTES" "limits.maxResultBytes"
  "MCP_USER_TOKEN" "nothing: stdio only" "SSL_CERT_FILE" "ca and ca.setSslCertFile" "PYTHONDONTWRITEBYTECODE" "nothing: always set"
  "MCP_SHUTDOWN_DELAY_SECONDS" "shutdown.delaySeconds" "MCP_SHUTDOWN_TIMEOUT_SECONDS" "shutdown.timeoutSeconds"
  "MCP_REQUEST_HEADER_SECONDS" "limits.requestHeaderSeconds" "MCP_REQUEST_BODY_SECONDS" "limits.requestBodySeconds"
) }}
{{- end }}

{{/*
The server's defaults the chart computes with when the values leave a setting null. They must
stay those of akko_mcp_atlas/config.py (DEFAULT_SHUTDOWN_TIMEOUT_SECONDS, the call budget) and
akko_mcp_atlas/shutdown.py (CANCEL_SECONDS).
*/}}
{{- define "mcp-atlas.serverDefaults" -}}
{{- toJson (dict "callTimeoutSeconds" 60 "shutdownTimeoutSeconds" 120 "cancelSeconds" 2) }}
{{- end }}

{{/*
The seconds the calls in flight have after SIGTERM (MCP_SHUTDOWN_TIMEOUT_SECONDS), by the
server's rule: shutdown.timeoutSeconds, else the call budget, else 120.
*/}}
{{- define "mcp-atlas.shutdownTimeout" -}}
{{- $v := .Values }}
{{- $d := include "mcp-atlas.serverDefaults" . | fromJson }}
{{- if not (kindIs "invalid" $v.shutdown.timeoutSeconds) }}
{{- $v.shutdown.timeoutSeconds }}
{{- else }}
{{- $call := ternary $d.callTimeoutSeconds $v.limits.callTimeoutSeconds (kindIs "invalid" $v.limits.callTimeoutSeconds) }}
{{- if gt (float64 $call) 0.0 }}{{ $call }}{{ else }}{{ $d.shutdownTimeoutSeconds }}{{ end }}
{{- end }}
{{- end }}

{{/*
The grace period a clean stop needs: the delay, the shutdown timeout, the moment the server gives
the calls it cancels to write their audit lines, and the margin, in whole seconds rounded up.
*/}}
{{- define "mcp-atlas.neededGrace" -}}
{{- $v := .Values }}
{{- $d := include "mcp-atlas.serverDefaults" . | fromJson }}
{{- $total := addf $v.shutdown.delaySeconds (include "mcp-atlas.shutdownTimeout" . | float64) $d.cancelSeconds $v.shutdown.marginSeconds }}
{{- ceil $total | int64 }}
{{- end }}

{{/* The pod's terminationGracePeriodSeconds: the value set, else the one a clean stop needs. */}}
{{- define "mcp-atlas.gracePeriod" -}}
{{- if kindIs "invalid" .Values.terminationGracePeriodSeconds }}
{{- include "mcp-atlas.neededGrace" . }}
{{- else }}
{{- .Values.terminationGracePeriodSeconds | int64 }}
{{- end }}
{{- end }}

{{/* Whether more than one replica may serve: replicaCount, or the HPA's maximum. */}}
{{- define "mcp-atlas.multiReplica" -}}
{{- if .Values.autoscaling.enabled }}
{{- if gt (int .Values.autoscaling.maxReplicas) 1 }}true{{ end }}
{{- else if gt (int .Values.replicaCount) 1 }}true{{ end }}
{{- end }}

{{/* The paths an Ingress host routes by default. */}}
{{- define "mcp-atlas.defaultPaths" -}}
{{- $paths := list (dict "path" (include "mcp-atlas.endpoint" .) "pathType" "Prefix") }}
{{- if .Values.auth.resourceUrl }}
{{- $paths = append $paths (dict "path" "/.well-known/oauth-protected-resource" "pathType" "Prefix") }}
{{- end }}
{{- if eq .Values.transport "sse" }}
{{- $paths = append $paths (dict "path" "/messages/" "pathType" "Prefix") }}
{{- end }}
{{- toJson $paths }}
{{- end }}

{{/* Mount paths. */}}
{{- define "mcp-atlas.caPath" -}}
/etc/mcp-atlas/ca/{{ .Values.ca.key }}
{{- end }}
{{- define "mcp-atlas.caEnabled" -}}
{{- if or .Values.ca.configMap .Values.ca.secret }}true{{- end }}
{{- end }}
{{- define "mcp-atlas.secretsDir" -}}
/etc/mcp-atlas/secrets
{{- end }}
{{- define "mcp-atlas.keytabPath" -}}
/etc/mcp-atlas/kerberos/atlas.keytab
{{- end }}
{{- define "mcp-atlas.krb5ConfPath" -}}
/etc/mcp-atlas/krb5/krb5.conf
{{- end }}

{{/* The pod security context, with the user and group left to the SCC on OpenShift. */}}
{{- define "mcp-atlas.podSecurityContext" -}}
{{- $ctx := deepCopy (.Values.podSecurityContext | default dict) }}
{{- if include "mcp-atlas.openshift" . }}
{{- $ctx = omit $ctx "runAsUser" "runAsGroup" "fsGroup" }}
{{- end }}
{{- toYaml $ctx }}
{{- end }}

{{/*
The environment shared by the server and the test pod: the ConfigMap, then the extra entries.
No secret is an environment variable: the server reads each one from its file (*_FILE), in the
volume of existingSecret, and reads it again when the Secret is rotated.
*/}}
{{- define "mcp-atlas.envFrom" -}}
{{- /* The chart's ConfigMap comes last: on a duplicate key, the last source wins. */}}
{{- with .Values.extraEnvFrom }}
{{ toYaml . }}
{{- end }}
- configMapRef:
    name: {{ include "mcp-atlas.fullname" . }}
{{- end }}

{{- define "mcp-atlas.env" -}}
{{- with .Values.extraEnv }}
{{ toYaml . }}
{{- end }}
{{- end }}

{{- define "mcp-atlas.volumeMounts" -}}
- name: tmp
  mountPath: /tmp
{{- if include "mcp-atlas.caEnabled" . }}
- name: ca
  mountPath: /etc/mcp-atlas/ca
  readOnly: true
{{- end }}
{{- if include "mcp-atlas.secretEnabled" . }}
- name: secrets
  mountPath: {{ include "mcp-atlas.secretsDir" . }}
  readOnly: true
{{- end }}
{{- if include "mcp-atlas.kerberosEnabled" . }}
- name: keytab
  mountPath: /etc/mcp-atlas/kerberos
  readOnly: true
{{- if .Values.atlas.kerberos.krb5ConfigMap }}
- name: krb5
  mountPath: /etc/mcp-atlas/krb5
  readOnly: true
{{- end }}
{{- end }}
{{- with .Values.extraVolumeMounts }}
{{ toYaml . }}
{{- end }}
{{- end }}

{{- define "mcp-atlas.volumes" -}}
- name: tmp
  emptyDir:
    sizeLimit: 64Mi
{{- if .Values.ca.configMap }}
- name: ca
  configMap:
    name: {{ .Values.ca.configMap | quote }}
    items:
      - key: {{ .Values.ca.key | quote }}
        path: {{ .Values.ca.key | quote }}
{{- else if .Values.ca.secret }}
- name: ca
  secret:
    secretName: {{ .Values.ca.secret | quote }}
    items:
      - key: {{ .Values.ca.key | quote }}
        path: {{ .Values.ca.key | quote }}
{{- end }}
{{- if include "mcp-atlas.secretEnabled" . }}
{{- $keys := .Values.existingSecret.keys }}
- name: secrets
  secret:
    secretName: {{ .Values.existingSecret.name | quote }}
    defaultMode: 0440
    items:
      {{- if eq .Values.atlas.identityMode "jwt" }}
      - key: {{ $keys.tokenExchangeClientSecret | quote }}
        path: token-exchange-client-secret
      {{- end }}
      {{- if include "mcp-atlas.passwordEnabled" . }}
      - key: {{ $keys.atlasPassword | quote }}
        path: atlas-password
      {{- end }}
      {{- if include "mcp-atlas.knoxEnabled" . }}
      - key: {{ $keys.knoxToken | quote }}
        path: knox-token
      {{- end }}
{{- end }}
{{- if include "mcp-atlas.kerberosEnabled" . }}
{{- $kt := .Values.atlas.kerberos.keytabSecret }}
- name: keytab
  secret:
    secretName: {{ $kt.name | quote }}
    defaultMode: 0440
    items:
      - key: {{ $kt.key | quote }}
        path: atlas.keytab
{{- with .Values.atlas.kerberos.krb5ConfigMap }}
- name: krb5
  configMap:
    name: {{ . | quote }}
    items:
      - key: {{ $.Values.atlas.kerberos.krb5ConfigKey | quote }}
        path: krb5.conf
{{- end }}
{{- end }}
{{- with .Values.extraVolumes }}
{{ toYaml . }}
{{- end }}
{{- end }}

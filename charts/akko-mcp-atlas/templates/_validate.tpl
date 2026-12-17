{{/*
Settings that cannot work, the ones the server would refuse at start included, refused at
render time with a message that names the value to change. A setting that works but leaves
something open renders, and NOTES.txt says what it leaves open (mcp-atlas.warnings below).
*/}}
{{- define "mcp-atlas.validate" -}}
{{- $v := .Values }}
{{- $mode := $v.atlas.identityMode }}
{{- $auth := include "mcp-atlas.atlasAuth" . }}
{{- $plain := include "mcp-atlas.plainUrls" . | fromJsonArray }}
{{- if eq $v.transport "stdio" }}
{{- fail "transport=stdio cannot be served by a pod: use streamable-http (the default) or sse." }}
{{- end }}
{{- if not $v.atlas.urls }}
{{- fail "atlas.urls is required: the address of Atlas, such as https://atlas.example.internal:21443, or each address of a high-availability pair." }}
{{- end }}
{{- range $v.atlas.urls }}
{{- $u := urlParse . }}
{{- if or (not (has $u.scheme (list "http" "https"))) (not $u.host) }}
{{- fail (printf "atlas.urls: %q is not an http or https URL with a host." .) }}
{{- end }}
{{- if or $u.userinfo $u.query $u.fragment (contains "?" .) (contains "#" .) }}
{{- fail "atlas.urls: an address must hold neither credentials, nor a query, nor a fragment." }}
{{- end }}
{{- end }}
{{- if and $plain (has $mode (list "jwt" "impersonation")) }}
{{- fail (printf "atlas.identityMode=%s requires https for every address of atlas.urls (http only to localhost, for a sidecar): %s sends the caller's identity with each request." $mode (ternary "the token of the caller" "doAs" (eq $mode "jwt"))) }}
{{- end }}
{{- if and $plain (has $auth (list "basic" "knox")) }}
{{- fail (printf "atlas.auth=%s requires https for every address of atlas.urls (http only to localhost, for a sidecar): a password or a Knox token never travels over http." $auth) }}
{{- end }}

{{- /* /ready must answer before the kubelet gives up on it. */}}
{{- $ready := $v.limits.readyTimeoutSeconds | default 3 }}
{{- with $v.readinessProbe }}
{{- if and .timeoutSeconds (ge (float64 $ready) (float64 .timeoutSeconds)) }}
{{- fail (printf "limits.readyTimeoutSeconds=%v is not under readinessProbe.timeoutSeconds=%v: the kubelet would give up on /ready before it answers; set it lower, or raise the probe's timeout." $ready .timeoutSeconds) }}
{{- end }}
{{- end }}
{{- $connect := $v.atlas.connectTimeoutSeconds | default 2 }}
{{- $timeout := $v.atlas.timeoutSeconds | default 10 }}
{{- if ge (float64 $connect) (float64 $timeout) }}
{{- fail (printf "atlas.connectTimeoutSeconds=%v is not under atlas.timeoutSeconds=%v (2 and 10 when null): the server refuses it at start." $connect $timeout) }}
{{- end }}

{{- /* The tools exposed: the server's own rules, at render time. */}}
{{- $sets := include "mcp-atlas.toolsets" . | fromJson }}
{{- $order := include "mcp-atlas.toolsetOrder" . | fromJsonArray }}
{{- range ($v.server.toolsets | default list) }}
{{- if not (hasKey $sets .) }}
{{- fail (printf "server.toolsets names %q, which is no group of tools; the groups are %s." . (join ", " $order)) }}
{{- end }}
{{- end }}
{{- $builtin := list }}
{{- range $order }}{{- $builtin = concat $builtin (get $sets .) }}{{- end }}
{{- range $v.server.tools }}
{{- if not (has . $builtin) }}
{{- fail (printf "server.tools names %q, which is no tool of the server; the tools are %s (a plugin's tools are exposed unless server.excludeTools names them)." . (join ", " $builtin)) }}
{{- end }}
{{- end }}
{{- if and (not (include "mcp-atlas.exposedTools" . | fromJsonArray)) (not $v.server.toolPlugins) (not $v.server.extensions) }}
{{- fail (printf "server.toolsets, server.tools and server.excludeTools leave no tool exposed: name a group (%s) or a tool." (join ", " $order)) }}
{{- end }}

{{- /* The door. */}}
{{- if and $v.auth.required (not $v.auth.enabled) }}
{{- fail "auth.required=true with auth.enabled=false: a door that requires a token it cannot verify, which the server refuses at start. Enable auth, or turn both off (service mode only)." }}
{{- end }}
{{- if not (and $v.auth.enabled $v.auth.required) }}
{{- if ne $mode "service" }}
{{- fail (printf "atlas.identityMode=%s requires auth.enabled=true and auth.required=true: the caller is known only from a verified token." $mode) }}
{{- end }}
{{- end }}
{{- if $v.auth.enabled }}
{{- if not $v.auth.jwksUrl }}
{{- fail "auth.jwksUrl is required when auth is enabled: the identity provider's JWKS endpoint." }}
{{- end }}
{{- if not $v.auth.issuer }}
{{- fail "auth.issuer is required when auth is enabled: the issuer the identity provider puts in its tokens (iss). Empty, the server refuses to start." }}
{{- end }}
{{- if not (or $v.auth.audience $v.auth.resourceUrl) }}
{{- fail "auth.audience or auth.resourceUrl is required when auth is enabled: the audience of the tokens issued for this server." }}
{{- end }}
{{- end }}
{{- with $v.auth.resourceUrl }}
{{- if not $v.auth.enabled }}
{{- fail "auth.resourceUrl requires auth.enabled=true: protected resource metadata from a server that verifies no token." }}
{{- end }}
{{- $endpoint := include "mcp-atlas.endpoint" $ }}
{{- $path := (urlParse .).path | trimSuffix "/" }}
{{- if ne $path $endpoint }}
{{- fail (printf "auth.resourceUrl has the path %q, but transport=%s serves %s: the published resource must be the URL hosts call." $path $v.transport $endpoint) }}
{{- end }}
{{- end }}

{{- /* The identity mode's credentials. */}}
{{- if eq $mode "jwt" }}
{{- $te := $v.atlas.tokenExchange }}
{{- if not (hasPrefix "https://" ($te.url | default "")) }}
{{- fail "atlas.identityMode=jwt requires atlas.tokenExchange.url, the provider's token endpoint, over https." }}
{{- end }}
{{- if not $te.clientId }}
{{- fail "atlas.identityMode=jwt requires atlas.tokenExchange.clientId: this server's confidential client at the provider." }}
{{- end }}
{{- if not $te.audience }}
{{- fail "atlas.identityMode=jwt requires atlas.tokenExchange.audience: the audience Atlas (Knox's JWT provider) accepts." }}
{{- end }}
{{- if has $te.audience (list $v.auth.audience $v.auth.resourceUrl) }}
{{- fail "atlas.tokenExchange.audience must differ from the audience this server accepts (auth.audience, auth.resourceUrl): a token issued for Atlas is refused at the door." }}
{{- end }}
{{- if not $v.existingSecret.name }}
{{- fail (printf "atlas.identityMode=jwt requires existingSecret.name: a Secret whose key %q holds the token exchange client's secret." $v.existingSecret.keys.tokenExchangeClientSecret) }}
{{- end }}
{{- else if eq $mode "impersonation" }}
{{- /* Kerberos always (mcp-atlas.atlasAuth): Atlas honours doAs only for it; atlas.auth is not read. */}}
{{- else if eq $mode "service" }}
{{- if not (has $v.atlas.auth (list "basic" "knox" "kerberos")) }}
{{- fail (printf "atlas.auth=%q: the service mode's account is basic, knox or kerberos." $v.atlas.auth) }}
{{- end }}
{{- if and (eq $auth "basic") (not $v.atlas.user) }}
{{- fail "atlas.auth=basic requires atlas.user: the server's own Atlas account." }}
{{- end }}
{{- if and (has $auth (list "basic" "knox")) (not $v.existingSecret.name) }}
{{- fail (printf "atlas.auth=%s requires existingSecret.name: a Secret whose key %q holds the %s." $auth (ternary $v.existingSecret.keys.atlasPassword $v.existingSecret.keys.knoxToken (eq $auth "basic")) (ternary "password" "Knox token" (eq $auth "basic"))) }}
{{- end }}
{{- else }}
{{- fail (printf "atlas.identityMode=%q: expected jwt (the default), impersonation or service." $mode) }}
{{- end }}
{{- if and (eq $mode "impersonation") (not $v.atlas.impersonationCheckUser) }}
{{- fail "atlas.identityMode=impersonation requires atlas.impersonationCheckUser: a user the proxy-user rule allows, other than the principal, which the server asks Atlas to serve before it starts." }}
{{- end }}
{{- if eq $auth "kerberos" }}
{{- $k := $v.atlas.kerberos }}
{{- if not $k.principal }}
{{- fail "ATLAS_AUTH=kerberos (atlas.identityMode=impersonation, or atlas.auth=kerberos) requires atlas.kerberos.principal: the server's own principal, such as mcp-atlas@EXAMPLE.ORG." }}
{{- end }}
{{- if not $k.keytabSecret.name }}
{{- fail "ATLAS_AUTH=kerberos requires atlas.kerberos.keytabSecret.name: the Secret that holds the principal's keytab (kubectl create secret generic ... --from-file=keytab=...)." }}
{{- end }}
{{- with $k.spn }}
{{- if not (regexMatch "^[^@]+@[^@]+$" .) }}
{{- fail (printf "atlas.kerberos.spn=%q must read <service>@<host>, such as HTTP@atlas.example.internal." .) }}
{{- end }}
{{- end }}
{{- end }}
{{- with $v.atlas.proxy }}
{{- $p := urlParse . }}
{{- if or (not (has $p.scheme (list "http" "https"))) (not $p.host) }}
{{- fail "atlas.proxy must be an http or https URL with a host." }}
{{- end }}
{{- end }}
{{- if and $v.ca.configMap $v.ca.secret }}
{{- fail "ca.configMap and ca.secret are both set: name one." }}
{{- end }}

{{- /* Exposure. */}}
{{- if $v.route.enabled }}
{{- if eq $v.route.tls.termination "reencrypt" }}
{{- if or (not $v.route.targetPort) (eq (toString $v.route.targetPort) "mcp") (eq (toString $v.route.targetPort) (toString $v.ports.mcp)) }}
{{- fail "route.tls.termination=reencrypt: the server listens in plain HTTP. Add a TLS listener (extraContainers), list its port in service.extraPorts and name it in route.targetPort, or use termination=edge." }}
{{- end }}
{{- end }}
{{- end }}
{{- if and $v.ingress.enabled (not $v.ingress.hosts) }}
{{- fail "ingress.enabled=true requires ingress.hosts." }}
{{- end }}
{{- if and $v.tests.enabled (not $v.service.exposeHealthPort) }}
{{- fail "tests.enabled=true calls the health Service: keep service.exposeHealthPort=true, or set tests.enabled=false." }}
{{- end }}
{{- if and $v.serviceMonitor.enabled (not $v.service.exposeHealthPort) }}
{{- fail "serviceMonitor.enabled=true scrapes /metrics on the health Service: keep service.exposeHealthPort=true." }}
{{- end }}
{{- /* A secret as a plain variable: the chart reads every secret from a file. */}}
{{- range $v.extraEnv }}
{{- if and (has (.name | default "") (list "ATLAS_PASSWORD" "ATLAS_KNOX_TOKEN" "ATLAS_TOKEN_EXCHANGE_CLIENT_SECRET")) (hasKey . "value") }}
{{- fail (printf "extraEnv sets %s as a value: a secret never goes in the values. Set existingSecret.name and existingSecret.keys; the chart mounts the Secret and the server reads the file." .name) }}
{{- end }}
{{- end }}
{{- if $v.networkPolicy.enabled }}
{{- if and (or $v.ingress.enabled (and $v.route.enabled (not $v.networkPolicy.ingress.openshiftRouter))) (not $v.networkPolicy.ingress.from) }}
{{- fail "networkPolicy.enabled=true with an Ingress (or a Route without networkPolicy.ingress.openshiftRouter) requires networkPolicy.ingress.from: the ingress controller's peers; without them the MCP port admits no one." }}
{{- end }}
{{- if not $v.networkPolicy.egress.atlas.to }}
{{- fail "networkPolicy.enabled=true requires networkPolicy.egress.atlas.to: the peers of Atlas, or of the Knox gateway in front of it (an ipBlock, or a namespace and pod selector)." }}
{{- end }}
{{- /* The Atlas rule must let through every port the server opens (atlas.urls, or atlas.proxy). */}}
{{- $needed := include "mcp-atlas.atlasEgressPorts" . | fromJsonArray }}
{{- $listed := $v.networkPolicy.egress.atlas.ports }}
{{- if and (not $listed) (not $needed) }}
{{- fail "networkPolicy.enabled=true with only loopback addresses in atlas.urls (a sidecar) requires networkPolicy.egress.atlas.ports: the ports the sidecar opens to Atlas." }}
{{- end }}
{{- if $listed }}
{{- $missing := list }}
{{- range $needed }}
{{- $p := int . }}
{{- $covered := false }}
{{- range $listed }}
{{- if and (kindIs "map" .) (not (kindIs "string" .port)) (hasKey . "port") }}
{{- $from := int .port }}
{{- $to := ternary $from (int (.endPort | default 0)) (not .endPort) }}
{{- if and (le $from $p) (le $p $to) (ne (upper (.protocol | default "TCP")) "UDP") }}{{- $covered = true }}{{- end }}
{{- end }}
{{- end }}
{{- if not $covered }}{{- $missing = append $missing $p }}{{- end }}
{{- end }}
{{- if $missing }}
{{- fail (printf "networkPolicy.egress.atlas.ports does not let through port %s, which atlas.urls (or atlas.proxy) opens (443 or 80 when an address names none): add it, or leave the list empty to take the ports from the addresses." (join ", " $missing)) }}
{{- end }}
{{- end }}
{{- if and $v.auth.enabled (not $v.networkPolicy.egress.identityProvider.to) }}
{{- fail "networkPolicy.enabled=true with auth enabled requires networkPolicy.egress.identityProvider.to: the peers of the JWKS and token endpoints." }}
{{- end }}
{{- if and (eq $auth "kerberos") (not $v.networkPolicy.egress.kdc.to) }}
{{- fail "networkPolicy.enabled=true with Kerberos requires networkPolicy.egress.kdc.to: the peers of the KDC." }}
{{- end }}
{{- end }}
{{- if $v.podDisruptionBudget.enabled }}
{{- $pdb := $v.podDisruptionBudget }}
{{- if and (not (kindIs "invalid" $pdb.minAvailable)) (not (kindIs "invalid" $pdb.maxUnavailable)) }}
{{- fail "podDisruptionBudget: set minAvailable or maxUnavailable, not both." }}
{{- end }}
{{- end }}
{{- if $v.autoscaling.enabled }}
{{- $a := $v.autoscaling }}
{{- if gt (int $a.minReplicas) (int $a.maxReplicas) }}
{{- fail (printf "autoscaling.minReplicas=%v is above autoscaling.maxReplicas=%v." $a.minReplicas $a.maxReplicas) }}
{{- end }}
{{- if and (kindIs "invalid" $a.targetCPUUtilizationPercentage) (kindIs "invalid" $a.targetMemoryUtilizationPercentage) }}
{{- fail "autoscaling.enabled=true needs a target: autoscaling.targetCPUUtilizationPercentage or autoscaling.targetMemoryUtilizationPercentage." }}
{{- end }}
{{- $requests := (($v.resources | default dict).requests | default dict) }}
{{- if and (not (kindIs "invalid" $a.targetCPUUtilizationPercentage)) (not $requests.cpu) }}
{{- fail "autoscaling.targetCPUUtilizationPercentage is a share of resources.requests.cpu, which is not set: set it, or the HorizontalPodAutoscaler has nothing to measure against." }}
{{- end }}
{{- if and (not (kindIs "invalid" $a.targetMemoryUtilizationPercentage)) (not $requests.memory) }}
{{- fail "autoscaling.targetMemoryUtilizationPercentage is a share of resources.requests.memory, which is not set: set it, or the HorizontalPodAutoscaler has nothing to measure against." }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Settings that work but leave something open, one line each: the risk and the safe setting.
NOTES.txt prints them at install and upgrade; the server says its own at start and in --check.
*/}}
{{- define "mcp-atlas.warnings" -}}
{{- $v := .Values }}
{{- $auth := include "mcp-atlas.atlasAuth" . }}
{{- if not (and $v.auth.enabled $v.auth.required) }}
WARNING: the door is open (auth.enabled={{ $v.auth.enabled }}, auth.required={{ $v.auth.required }}): every caller reads Atlas as the server's account without a verified token. Safe setting: auth.enabled=true and auth.required=true.
{{ end }}
{{- if and $v.auth.enabled (not (hasPrefix "https://" $v.auth.jwksUrl)) }}
WARNING: the JWKS is fetched over http ({{ $v.auth.jwksUrl }}): anyone on the path could substitute keys and mint accepted tokens. Safe setting: an https auth.jwksUrl.
{{ end }}
{{- if and (eq $auth "kerberos") (include "mcp-atlas.plainUrls" . | fromJsonArray) }}
WARNING: atlas.urls has an http address: Kerberos authenticates the account, but nothing authenticates Atlas or protects its answers without https. Safe setting: https addresses.
{{ end }}
{{- if and (eq $auth "kerberos") (not $v.atlas.kerberos.krb5ConfigMap) }}
WARNING: atlas.kerberos.krb5ConfigMap is empty: the image has no /etc/krb5.conf, so the realm's KDC is found by DNS only (SRV records). Safe setting: a ConfigMap holding the realm's krb5.conf.
{{ end }}
{{- if ne $v.service.type "ClusterIP" }}
WARNING: service.type={{ $v.service.type }} serves the MCP port in plain HTTP outside the cluster, bearer tokens in clear. Safe setting: a ClusterIP Service behind an Ingress or a Route with TLS, or a TLS-terminating load balancer in front.
{{ end }}
{{- if and (eq $v.atlas.identityMode "jwt") (not $v.atlas.tokenExchange.verify) }}
WARNING: atlas.tokenExchange.verify=false: the token endpoint's certificate is not verified, so the server cannot know whom it sends its client secret and the callers' tokens to. Safe setting: atlas.tokenExchange.verify=true, with ca.configMap or ca.secret for an internal certificate authority.
{{ end }}
{{- $managed := include "mcp-atlas.managedEnv" . | fromJson }}
{{- range $v.extraEnv }}
{{- if hasKey $managed (.name | default "") }}
WARNING: extraEnv sets {{ .name }}, which the chart manages: it overrides the chart's value, out of reach of its render-time checks. Safe setting: {{ get $managed .name }}.
{{ end }}
{{- end }}
{{- if include "mcp-atlas.multiReplica" . }}
{{- $replicas := ternary (printf "up to %v replicas (autoscaling)" $v.autoscaling.maxReplicas) (printf "replicaCount=%v" $v.replicaCount) $v.autoscaling.enabled }}
{{- $affinity := eq $v.service.sessionAffinity "ClientIP" }}
{{- if and (eq $v.transport "streamable-http") (not $v.server.statelessHttp) (not $affinity) }}
WARNING: {{ $replicas }} with server.statelessHttp=false and no affinity: a client of a 2025 protocol revision whose next request reaches another replica gets 404 "Session not found". Safe setting: server.statelessHttp=true; or service.sessionAffinity=ClientIP.
{{ end }}
{{- if and (eq $v.transport "sse") (not $affinity) }}
WARNING: {{ $replicas }} with transport=sse and no affinity: an SSE session lives in one replica, and a message posted to another one is refused. Safe setting: transport=streamable-http (any replica answers); or service.sessionAffinity=ClientIP.
{{ end }}
{{- if not $v.podDisruptionBudget.enabled }}
WARNING: {{ $replicas }} without a disruption budget: a node drain may evict every replica at once. Safe setting: podDisruptionBudget.enabled=true with podDisruptionBudget.maxUnavailable=1.
{{ end }}
{{- end }}
{{- $needed := include "mcp-atlas.neededGrace" . | int64 }}
{{- if lt (include "mcp-atlas.gracePeriod" . | int64) $needed }}
WARNING: terminationGracePeriodSeconds={{ $v.terminationGracePeriodSeconds }} is below the {{ $needed }} s a clean stop needs (shutdown.delaySeconds, the shutdown timeout of {{ include "mcp-atlas.shutdownTimeout" . }} s, the cancels, shutdown.marginSeconds): a call still running when the pod is killed ends without its audit line. Safe setting: terminationGracePeriodSeconds=null (computed), or a lower shutdown.timeoutSeconds.
{{ end }}
{{- if $v.podDisruptionBudget.enabled }}
{{- $pdb := $v.podDisruptionBudget }}
{{- $min := ternary 1 $pdb.minAvailable (and (kindIs "invalid" $pdb.minAvailable) (kindIs "invalid" $pdb.maxUnavailable)) }}
{{- if and (not (kindIs "invalid" $min)) (not (kindIs "string" $min)) (not $v.autoscaling.enabled) (ge (int $min) (int $v.replicaCount)) }}
WARNING: podDisruptionBudget.minAvailable={{ $min }} with replicaCount={{ $v.replicaCount }} blocks every node drain. Safe setting: a higher replicaCount, a lower minAvailable, or maxUnavailable.
{{ end }}
{{- end }}
{{- end }}

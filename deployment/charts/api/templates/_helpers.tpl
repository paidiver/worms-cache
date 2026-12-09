{{- define "worms-cache-api.image" -}}
{{- $tag := required "Set api.image.tag to a published, versioned API image tag" .Values.api.image.tag -}}
{{- if eq (toString $tag) "latest" -}}
{{- fail "api.image.tag must be a versioned tag; latest is not supported" -}}
{{- end -}}
{{- printf "%s:%s" .Values.api.image.repository (toString $tag) -}}
{{- end -}}

{{/*
Expand the name of the chart.
*/}}
{{- define "worms-cache-api.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
We truncate at 63 chars because some Kubernetes name fields are limited to this (by the DNS naming spec).
If release name contains chart name it will be used as a full name.
*/}}
{{- define "worms-cache-api.fullname" -}}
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

{{/*
Create chart name and version as used by the chart label.
*/}}
{{- define "worms-cache-api.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels
*/}}
{{- define "worms-cache-api.labels" -}}
helm.sh/chart: {{ include "worms-cache-api.chart" . }}
{{ include "worms-cache-api.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels
*/}}
{{- define "worms-cache-api.selectorLabels" -}}
app.kubernetes.io/name: {{ include "worms-cache-api.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

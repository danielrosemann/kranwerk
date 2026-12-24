package orchestrator

import "strings"

// DockerProxyAllowlist: only safe Docker API paths pass.
var dockerAllowPrefixes = []string{
	"/containers/json", "/containers/", "/images/json",
	"/networks", "/volumes", "/_ping", "/version", "/info",
}
var dockerDenyContains = []string{"/exec", "/attach", "/archive", "privileged"}

func DockerProxyAllowed(method, path string) bool {
	lower := strings.ToLower(path)
	for _, deny := range dockerDenyContains {
		if strings.Contains(lower, deny) {
			return false
		}
	}
	if method == "DELETE" {
		return false
	}
	for _, prefix := range dockerAllowPrefixes {
		if strings.HasPrefix(path, prefix) {
			return true
		}
	}
	return false
}

// TenantGuard: every query must carry a tenant.
func TenantGuard(tenantID string) bool { return strings.TrimSpace(tenantID) != "" }

// DBDriver: supported databases, no lock-in.
func DBDriver(url string) string {
	switch {
	case strings.HasPrefix(url, "postgres://"), strings.HasPrefix(url, "postgresql://"):
		return "postgres"
	case strings.HasPrefix(url, "mysql://"):
		return "mysql"
	case strings.HasPrefix(url, "sqlite://"), strings.HasSuffix(url, ".db"):
		return "sqlite"
	default:
		return "unknown"
	}
}

// LeaderElection: deterministic leader among healthy nodes.
func Leader(nodes []string, healthy map[string]bool) string {
	for _, node := range nodes {
		if healthy[node] {
			return node
		}
	}
	return ""
}

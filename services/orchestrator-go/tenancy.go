package orchestrator

import "fmt"

// Tenant isolation: scope every key/query by tenant.
func TenantKey(tenantID, key string) (string, error) {
	if !TenantGuard(tenantID) {
		return "", fmt.Errorf("tenant required")
	}
	return tenantID + ":" + key, nil
}

func TenantCanAccess(ownerTenant, requestTenant string) bool {
	return ownerTenant != "" && ownerTenant == requestTenant
}

// RLS policy SQL for Postgres (second wall).
func RLSPolicySQL(table string) string {
	return fmt.Sprintf("ALTER TABLE %s ENABLE ROW LEVEL SECURITY;\nCREATE POLICY tenant_isolation ON %s USING (tenant_id = current_setting('app.tenant_id'));", table, table)
}

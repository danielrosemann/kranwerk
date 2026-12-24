package orchestrator

import (
	"fmt"
	"os"
)

// DBConfig from env: self-hosted Supabase/Postgres, MySQL, SQLite.
type DBConfig struct {
	Driver string
	URL    string
}

func LoadDBConfig() (DBConfig, error) {
	url := os.Getenv("DATABASE_URL")
	if url == "" {
		url = "sqlite://infra-pilot.db"
	}
	driver := DBDriver(url)
	if driver == "unknown" {
		return DBConfig{}, fmt.Errorf("unsupported DATABASE_URL")
	}
	return DBConfig{Driver: driver, URL: url}, nil
}

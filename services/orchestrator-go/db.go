package orchestrator

import (
	"context"
	"fmt"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

// DB wraps a pgx pool, replacing asyncpg/psycopg2. pgx is the one
// deliberate dependency of the Go campaign (no stdlib Postgres driver).
type DB struct {
	pool *pgxpool.Pool
}

func ConnectDB(ctx context.Context, url string) (*DB, error) {
	pool, err := pgxpool.New(ctx, url)
	if err != nil {
		return nil, err
	}
	pingCtx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	if err := pool.Ping(pingCtx); err != nil {
		pool.Close()
		return nil, fmt.Errorf("postgres ping: %w", err)
	}
	return &DB{pool: pool}, nil
}

func (d *DB) Close() { d.pool.Close() }

func (d *DB) Healthy(ctx context.Context) bool {
	ctx, cancel := context.WithTimeout(ctx, 2*time.Second)
	defer cancel()
	return d.pool.Ping(ctx) == nil
}

// RecordEvent persists an event row (events table from the Python schema).
func (d *DB) RecordEvent(ctx context.Context, event Event) error {
	_, err := d.pool.Exec(ctx,
		`INSERT INTO events (type, source, message, created_at) VALUES ($1, $2, $3, $4)`,
		event.Type, event.Source, event.Message, event.CreatedAt)
	return err
}

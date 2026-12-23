package orchestrator

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"strings"
	"time"
)

// DockerClient talks to the Docker Engine API over the Unix socket,
// replacing the docker Python SDK. Stdlib only.
type DockerClient struct {
	http *http.Client
}

func NewDockerClient(socketPath string) *DockerClient {
	if socketPath == "" {
		socketPath = "/var/run/docker.sock"
	}
	return &DockerClient{http: &http.Client{
		Timeout: 30 * time.Second,
		Transport: &http.Transport{
			DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
				return (&net.Dialer{}).DialContext(ctx, "unix", socketPath)
			},
		},
	}}
}

func (c *DockerClient) do(ctx context.Context, method, path string, body io.Reader) ([]byte, int, error) {
	req, err := http.NewRequestWithContext(ctx, method, "http://docker"+path, body)
	if err != nil {
		return nil, 0, err
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err := c.http.Do(req)
	if err != nil {
		return nil, 0, err
	}
	defer resp.Body.Close()
	data, err := io.ReadAll(resp.Body)
	return data, resp.StatusCode, err
}

type Container struct {
	ID     string            `json:"Id"`
	Names  []string          `json:"Names"`
	Image  string            `json:"Image"`
	State  string            `json:"State"`
	Status string            `json:"Status"`
	Labels map[string]string `json:"Labels"`
}

func (c *DockerClient) ListContainers(ctx context.Context, all bool) ([]Container, error) {
	data, status, err := c.do(ctx, http.MethodGet, fmt.Sprintf("/containers/json?all=%v", all), nil)
	if err != nil {
		return nil, err
	}
	if status != 200 {
		return nil, fmt.Errorf("docker list status %d: %s", status, data)
	}
	var containers []Container
	return containers, json.Unmarshal(data, &containers)
}

func (c *DockerClient) Start(ctx context.Context, id string) error {
	return c.action(ctx, id, "start")
}
func (c *DockerClient) Stop(ctx context.Context, id string) error {
	return c.action(ctx, id, "stop")
}
func (c *DockerClient) Restart(ctx context.Context, id string) error {
	return c.action(ctx, id, "restart")
}

func (c *DockerClient) action(ctx context.Context, id, action string) error {
	data, status, err := c.do(ctx, http.MethodPost, "/containers/"+id+"/"+action, nil)
	if err != nil {
		return err
	}
	if status != 204 && status != 304 {
		return fmt.Errorf("docker %s status %d: %s", action, status, data)
	}
	return nil
}

func (c *DockerClient) Create(ctx context.Context, name, image string, env []string) (string, error) {
	payload, _ := json.Marshal(map[string]any{"Image": image, "Env": env})
	data, status, err := c.do(ctx, http.MethodPost, "/containers/create?name="+name, strings.NewReader(string(payload)))
	if err != nil {
		return "", err
	}
	if status != 201 {
		return "", fmt.Errorf("docker create status %d: %s", status, data)
	}
	var created struct {
		ID string `json:"Id"`
	}
	return created.ID, json.Unmarshal(data, &created)
}

func (c *DockerClient) Remove(ctx context.Context, id string, force bool) error {
	data, status, err := c.do(ctx, http.MethodDelete, fmt.Sprintf("/containers/%s?force=%v", id, force), nil)
	if err != nil {
		return err
	}
	if status != 204 {
		return fmt.Errorf("docker remove status %d: %s", status, data)
	}
	return nil
}

func (c *DockerClient) Ping(ctx context.Context) error {
	_, status, err := c.do(ctx, http.MethodGet, "/_ping", nil)
	if err != nil {
		return err
	}
	if status != 200 {
		return fmt.Errorf("docker ping status %d", status)
	}
	return nil
}

package orchestrator

import (
	"fmt"
	"strconv"
	"strings"
	"time"
)

// CronSchedule is a 5-field cron expression (minute hour dom month dow),
// replacing croniter. Supports *, lists, ranges and steps.
type CronSchedule struct {
	fields [5]map[int]bool
	expr   string
}

var cronBounds = [5][2]int{{0, 59}, {0, 23}, {1, 31}, {1, 12}, {0, 6}}

func ParseCron(expr string) (*CronSchedule, error) {
	parts := strings.Fields(expr)
	if len(parts) != 5 {
		return nil, fmt.Errorf("cron needs 5 fields: %q", expr)
	}
	s := &CronSchedule{expr: expr}
	for i, part := range parts {
		set, err := parseCronField(part, cronBounds[i][0], cronBounds[i][1])
		if err != nil {
			return nil, err
		}
		s.fields[i] = set
	}
	return s, nil
}

func parseCronField(field string, min, max int) (map[int]bool, error) {
	set := map[int]bool{}
	for _, item := range strings.Split(field, ",") {
		step := 1
		base := item
		if slash := strings.Index(item, "/"); slash >= 0 {
			base = item[:slash]
			n, err := strconv.Atoi(item[slash+1:])
			if err != nil || n <= 0 {
				return nil, fmt.Errorf("bad step %q", item)
			}
			step = n
		}
		lo, hi := min, max
		if base != "*" {
			if dash := strings.Index(base, "-"); dash >= 0 {
				var err error
				lo, err = strconv.Atoi(base[:dash])
				if err != nil {
					return nil, err
				}
				hi, err = strconv.Atoi(base[dash+1:])
				if err != nil {
					return nil, err
				}
			} else {
				n, err := strconv.Atoi(base)
				if err != nil {
					return nil, err
				}
				lo, hi = n, n
			}
		}
		if lo < min || hi > max || lo > hi {
			return nil, fmt.Errorf("out of range %q", item)
		}
		for v := lo; v <= hi; v += step {
			set[v] = true
		}
	}
	return set, nil
}

func (s *CronSchedule) matches(t time.Time) bool {
	return s.fields[0][t.Minute()] && s.fields[1][t.Hour()] &&
		s.fields[2][t.Day()] && s.fields[3][int(t.Month())] &&
		s.fields[4][int(t.Weekday())]
}

// Next returns the first firing strictly after the given time.
func (s *CronSchedule) Next(after time.Time) time.Time {
	t := after.Truncate(time.Minute).Add(time.Minute)
	for i := 0; i < 60*24*366; i++ {
		if s.matches(t) {
			return t
		}
		t = t.Add(time.Minute)
	}
	return time.Time{}
}

func (s *CronSchedule) String() string { return s.expr }

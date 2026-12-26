package runtime

import "time"

// 状态判定和封闭发布路径必须在同一把锁下完成，等待任务退出不占用读循环。
func (r *Runtime) abort(id, session, runID string) {
	ack := func(ids ...string) {
		if ids == nil {
			ids = []string{}
		}
		r.reply(id, Frame{"aborted": true, "aborted_run_ids": ids})
	}
	m := r.mem
	m.mu.Lock()
	v := m.runs[runID]
	switch {
	case v == nil:
		m.mu.Unlock()
		r.Reject(id, "not_found")
		return
	case v.session != session:
		m.mu.Unlock()
		r.Reject(id, "invalid_request")
		return
	case v.terminal:
		m.mu.Unlock()
		ack()
		return
	case v.aborting:
		m.mu.Unlock()
		go func() {
			select {
			case <-v.confirmed:
				ack()
			case <-r.ctx.Done():
			}
		}()
		return
	}
	v.aborting = true
	v.confirmed = make(chan struct{})
	cancel := v.cancel
	m.mu.Unlock()
	cancel()
	go func() {
		select {
		case <-v.done:
			m.mu.Lock()
			if v.terminal || r.ctx.Err() != nil {
				m.mu.Unlock()
				return
			}
			r.complete(v)
			m.mu.Unlock()
			r.emit(v, Frame{"state": "aborted", "stopReason": "aborted"})
			ack(v.id)
			close(v.confirmed)
		case <-time.After(r.abortWait):
			// 不能把仅发出 cancel 当作取消成功。
			r.Reject(id, "abort_timeout")
			r.Close()
		case <-r.ctx.Done():
		}
	}()
}

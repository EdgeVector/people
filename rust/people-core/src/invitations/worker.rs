use super::*;
use signal_hook::{
    consts::{SIGINT, SIGTERM},
    flag, low_level, SigId,
};
use std::{
    sync::{
        atomic::{AtomicBool, AtomicUsize, Ordering},
        Arc,
    },
    thread,
    time::{Duration, Instant},
};

struct Watch {
    stop: Arc<AtomicBool>,
    handlers: Vec<SigId>,
    parent_pipe: bool,
}
impl Drop for Watch {
    fn drop(&mut self) {
        for id in self.handlers.drain(..) {
            low_level::unregister(id);
        }
    }
}
impl Watch {
    fn start(parent_pipe: bool) -> Result<Self> {
        let mut watch = Self {
            stop: Arc::new(AtomicBool::new(false)),
            handlers: Vec::new(),
            parent_pipe,
        };
        for sig in [SIGTERM, SIGINT] {
            watch
                .handlers
                .push(flag::register(sig, watch.stop.clone())?);
        }
        Ok(watch)
    }
    fn stopped(&self) -> bool {
        if self.stop.load(Ordering::Relaxed) {
            return true;
        }
        if !self.parent_pipe {
            return false;
        }
        // The parent only holds the writer. Input or EOF both request shutdown.
        // SAFETY: poll borrows one initialized pollfd for the duration of the call.
        let mut fd = libc::pollfd {
            fd: libc::STDIN_FILENO,
            events: libc::POLLIN,
            revents: 0,
        };
        let n = unsafe { libc::poll(&mut fd, 1, 0) };
        n > 0
            || (n < 0 && std::io::Error::last_os_error().kind() != std::io::ErrorKind::Interrupted)
    }
}
impl Node {
    pub(super) fn watch_invitations(
        &self,
        journal: &Journal,
        interval: u64,
        parent_pipe: bool,
    ) -> Result<Value> {
        let watch = Watch::start(parent_pipe)?;
        while !watch.stopped() {
            self.process_invitations(journal, &|| watch.stopped())?;
            let deadline = Instant::now() + Duration::from_millis(interval);
            while !watch.stopped() && Instant::now() < deadline {
                thread::sleep(
                    deadline
                        .saturating_duration_since(Instant::now())
                        .min(Duration::from_millis(250)),
                );
            }
        }
        Ok(json!({"stopped":true}))
    }
    pub(super) fn process_invitations(
        &self,
        journal: &Journal,
        stop: &(dyn Fn() -> bool + Sync),
    ) -> Result<Value> {
        let ids = journal.operations()?;
        let next = AtomicUsize::new(0);
        thread::scope(|scope| -> Result<()> {
            let mut handles = Vec::new();
            for _ in 0..ids.len().min(4) {
                handles.push(scope.spawn(|| -> Result<()> {
                    while !stop() {
                        let Some(id) = ids.get(next.fetch_add(1, Ordering::Relaxed)) else {
                            break;
                        };
                        Service::new(self, journal).process_one(id, stop)?;
                    }
                    Ok(())
                }));
            }
            for handle in handles {
                handle
                    .join()
                    .map_err(|_| anyhow!("invitation worker stopped unexpectedly"))??;
            }
            Ok(())
        })?;
        Ok(json!({"processed":ids.len()}))
    }
}
impl Service<'_> {
    fn process_one(&self, id: &str, stop: &dyn Fn() -> bool) -> Result<()> {
        let _lock = self.journal.lock(id)?;
        let Some(mut s) = self.journal.load(id)? else {
            return Ok(());
        };
        if stop() || s["kind"] == "alias" {
            return Ok(());
        }
        match string(&s, "status")? {
            "complete" | "ready" | "expired" | "failed" => return Ok(()),
            "cancelled"
                if s["kind"] != "owner"
                    || s["cancellationDelivered"] == true
                    || expired(&s["invite"])? =>
            {
                return Ok(())
            }
            _ => {}
        }
        let outcome = match string(&s, "kind")? {
            "owner" => self.process_owner(&mut s),
            "join" => self.process_join(&mut s),
            _ => Err(anyhow!("unknown invitation journal kind")),
        };
        if let Err(e) = outcome {
            self.failure(&mut s, &e, true)?
        }
        Ok(())
    }
}

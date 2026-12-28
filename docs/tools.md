# Tools

Version 1.0 is in development. It has one tool.

| Tool | Content |
|---|---|
| `job_status(job_id?, cancel?)` | The background jobs, the state or the result of one job, or the cancel of a job |

A tool call that takes longer than 20 s becomes a background job. The answer starts with
"⏳" and gives the job ID, and the work continues. A finished job stays 1 h (the 50 newest
finished jobs). The jobs are in the memory of the server process: a restart of the server
loses them.

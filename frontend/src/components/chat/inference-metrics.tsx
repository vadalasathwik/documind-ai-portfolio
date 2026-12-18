import type { Metrics } from "@/lib/api";

type Props = { metrics?: Metrics };

export function InferenceMetrics({ metrics }: Props) {
  if (!metrics) return null;
  const candidates: ([string, string] | null)[] = [
    metrics.generated_tokens !== null ? [`${metrics.generated_tokens} tokens`, "Generated output tokens"] : null,
    metrics.tokens_per_second !== null ? [`${metrics.tokens_per_second} tok/s`, "Model evaluation throughput"] : null,
    metrics.client_time_to_first_token_ms != null ? [`TTFT ${(metrics.client_time_to_first_token_ms / 1000).toFixed(1)}s`, "Time from browser request to first visible answer text"]
      : metrics.time_to_first_token_ms !== null ? [`TTFT ${(metrics.time_to_first_token_ms / 1000).toFixed(1)}s`, "Backend time to first generated text"] : null,
    metrics.end_to_end_request_duration_ms !== null ? [`Request ${(metrics.end_to_end_request_duration_ms / 1000).toFixed(1)}s`, "Backend request duration"] : null,
    metrics.backend_inference_duration_ms !== null ? [`Inference ${(metrics.backend_inference_duration_ms / 1000).toFixed(1)}s`, "Backend Ollama inference duration"] : null,
    metrics.model_load_duration_ms !== null ? [`Load ${(metrics.model_load_duration_ms / 1000).toFixed(1)}s`, "Ollama model load duration"] : null,
  ];
  const values: [string, string][] = [];
  for (const item of candidates) if (item) values.push(item);
  if (!values.length) return <span className="telemetry-unavailable">Inference metrics unavailable</span>;
  return <div className="telemetry-pills" aria-label="Inference telemetry">{values.map(([label, title]) => <span className="telemetry-pill" key={label} title={title}>{label}</span>)}</div>;
}

# Route audio level (approved)

Measure the digital audio signal, independently of configured volume, without recording audio or changing hardware. For MQTT-enabled routes publish a 0–100 percent sampled peak maximum over a rolling 10-second window every second, with Home Assistant sensor discovery. This is not acoustic loudness; Windows endpoint meters precede master attenuation and software meters do not observe exclusive-mode streams.

Use the route's exact Windows endpoint/application when supported. DDC/AVR and other providers may explicitly select a Windows render endpoint; never guess that the default output is their audio source. Unsupported, missing or failed measurement is unavailable, not zero. Source selection defaults to automatic, may be disabled, and is persisted inside optional mqtt_sync metadata without changing existing schema-13 routes.

Read-only sampling runs on a separate cancellable daemon, never Tk or the serialized control worker. Each runtime owns its samples; replacement/shutdown stops publishing before releasing resources. No per-sample diagnostic spam. Publish unretained level values with expiry; discovery is retained and cleaned up with the route. No additional dependencies, live tests, commits or release actions.

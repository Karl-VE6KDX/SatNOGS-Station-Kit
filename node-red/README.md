# Node-RED dashboard (optional)

A flow for the classic `node-red-dashboard` that shows the grader's results (via MQTT) and your station's upcoming passes.

1. Set up the grader with MQTT (see [`../grader/README.md`](../grader/README.md)); the flow listens on `satnogs/grade`.
2. In Node-RED: menu → Import → select `satnogs-dashboard-flow.json`.
3. Open the **SatNOGS: future passes** http request node and replace `YOUR_STATION_ID` in its URL with your station number. (Leave the **SatNOGS: next page** node's URL empty: it reads the following pages, since SatNOGS lists future passes 25 at a time, furthest away first.)
4. Check the MQTT broker node points at your broker (default `localhost:1883`), then Deploy.

The station dashboard in `../dashboard` shows the same information without Node-RED or MQTT.

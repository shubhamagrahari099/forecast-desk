"""Turn on CloudWatch export of traces on the lab host (CW_EXPORT=1), restart the API, verify.

The code itself ships with deploy/release.py; this only changes one setting and rolls it back on failure."""
from ssm import AS_SERVICE, host, send

check = AS_SERVICE.format(cwd="/opt/forecast", script="deploy/host/check_monitor.py")
print(send(host(), f"""cd /opt/forecast
cp /etc/forecast.env /etc/forecast.env.bak
sed -i '/^CW_EXPORT=/d' /etc/forecast.env
echo 'CW_EXPORT=1' >> /etc/forecast.env
systemctl restart forecast-api
if ! curl --retry 10 --retry-delay 2 --retry-connrefused -fsS http://127.0.0.1:8000/config; then
  cp /etc/forecast.env.bak /etc/forecast.env
  systemctl restart forecast-api
  exit 1
fi
systemctl is-active forecast-worker
{check}""", polls=120))

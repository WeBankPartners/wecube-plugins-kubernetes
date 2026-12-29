#!/bin/bash
set -euo pipefail

log() {
  printf 'sidecar-entrypoint: %s\n' "$*" >&2
}

fail() {
  log "$*"
  exit 1
}

parse_elk_address() {
  local address=$1 authority default_port=9200
  elk_tls=Off
  case "$address" in
    https://*)
      elk_tls=On
      default_port=443
      address=${address#https://}
      ;;
    http://*) address=${address#http://} ;;
    *://*) fail 'ELK_ADDRESS must use HTTP or HTTPS' ;;
  esac
  authority=${address%%/*}
  if [[ $authority =~ ^\[([0-9a-fA-F:.]+)\](:([0-9]{1,5}))?$ ]]; then
    elk_host=${BASH_REMATCH[1]}
    elk_port=${BASH_REMATCH[3]:-$default_port}
  elif [[ $authority =~ ^([[:alnum:]_.-]+)(:([0-9]{1,5}))?$ ]]; then
    elk_host=${BASH_REMATCH[1]}
    elk_port=${BASH_REMATCH[3]:-$default_port}
  else
    fail 'ELK_ADDRESS must contain a hostname and an optional port'
  fi
  (( 10#$elk_port >= 1 && 10#$elk_port <= 65535 )) || fail 'ELK_ADDRESS port is out of range'
}

download_s3_ca() {
  local uri=$1 endpoint=$2
  local -a endpoint_option=()
  if [[ -n $endpoint ]]; then
    endpoint_option=(--endpoint-url "$endpoint")
  fi
  AWS_IGNORE_CONFIGURED_ENDPOINT_URLS=true AWS_MAX_ATTEMPTS=3 \
    AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:-us-east-1}" \
    aws s3 cp "${endpoint_option[@]}" "$uri" "$ca_file" --only-show-errors \
    --no-progress --cli-connect-timeout 5 --cli-read-timeout 15 >/dev/null 2>&1 \
    || fail 'S3 CA download failed'
}

download_ca() {
  local uri=${ELK_CA_S3_URI:-} expected=${ELK_CA_SHA256:-} hash endpoint
  if [[ -z $uri && -z $expected ]]; then
    return
  fi
  if [[ -z $expected && -r /etc/monitor-sidecar-elk-ca.sha256 ]]; then
    read -r expected < /etc/monitor-sidecar-elk-ca.sha256
  fi
  [[ $expected =~ ^[[:xdigit:]]{64}$ ]] || fail 'CA downloads require a trusted SHA-256'

  ca_file=$runtime_dir/elk-ca.pem
  case "$uri" in
    s3://*)
      endpoint=${AWS_ENDPOINT_URL_S3:-${AWS_ENDPOINT_URL:-}}
      case "$endpoint" in
        http://*|https://*|'') ;;
        *) fail 'S3 endpoint must use HTTP or HTTPS' ;;
      esac
      download_s3_ca "$uri" "$endpoint"
      ;;
    http://*)
      [[ $uri =~ ^(http://[^/]+)/([^/]+)/([^?#]+)$ ]] || fail 'expected http://endpoint/bucket/key'
      download_s3_ca "s3://${BASH_REMATCH[2]}/${BASH_REMATCH[3]}" "${BASH_REMATCH[1]}"
      ;;
    https://*)
      curl --proto '=https' --proto-redir '=https' --fail --silent --location \
        --connect-timeout 5 --max-time 25 --retry 2 --retry-max-time 55 \
        --output "$ca_file" -- "$uri" || fail 'HTTPS CA download failed'
      ;;
    *) fail 'ELK_CA_S3_URI must use s3://, http:// or https://' ;;
  esac

  hash=$(sha256sum < "$ca_file")
  [[ ${hash%% *} == "${expected,,}" ]] || fail 'CA SHA-256 mismatch'
  log 'ELK CA downloaded and verified'
}

write_fluent_bit_config() {
  local config=$1
  cat > "$config" <<EOF
[SERVICE]
    Flush              1
    Daemon             Off
    Log_Level          info
    Parsers_File       /etc/fluent-bit/parsers.conf

[INPUT]
    Name               tail
    Path               \${SIDECAR_LOG_GLOB}
    Tag                sidecar.logs
    Refresh_Interval   1
    Read_from_Head     On
    DB                 /app/monitor/data/fluent-bit/tail.db
    Mem_Buf_Limit      5MB
    Skip_Long_Lines    On

[OUTPUT]
    Name               es
    Match              *
    Host               $elk_host
    Port               $elk_port
    tls                $elk_tls
    Suppress_Type_Name On
    Replace_Dots       On
EOF
  if [[ $elk_tls == On ]]; then
    printf '    tls.verify         On\n    tls.verify_hostname On\n' >> "$config"
    if [[ -n $ca_file ]]; then
      printf '    tls.ca_file        %s\n' "$ca_file" >> "$config"
    fi
  fi
  if [[ -n ${ELK_USERNAME:-} ]]; then
    printf '    HTTP_User          ${ELK_USERNAME}\n    HTTP_Passwd        ${ELK_PASSWORD}\n' >> "$config"
  fi
  if [[ -n ${ELK_INDEX:-} ]]; then
    printf '    Index              ${ELK_INDEX}\n' >> "$config"
  fi
}

cleanup() {
  if (( ${#children[@]} )); then
    kill "${children[@]}" 2>/dev/null || true
    wait "${children[@]}" 2>/dev/null || true
  fi
  rm -rf -- "$runtime_dir"
}

log_glob=${__FILE_LOG_PATH__:-}
if [[ -z $log_glob && -n ${LOG_PATH:-} ]]; then
  log_glob=${LOG_PATH%/}/*.log
fi
if [[ -z ${ELK_ADDRESS:-} || -z $log_glob ]]; then
  log 'ELK_ADDRESS and a log path are required to enable Fluent Bit'
  exec /bin/node_exporter "$@"
fi
parse_elk_address "$ELK_ADDRESS"
if [[ -n ${ELK_USERNAME:-} && -z ${ELK_PASSWORD:-} || -z ${ELK_USERNAME:-} && -n ${ELK_PASSWORD:-} ]]; then
  fail 'configure both ELK_USERNAME and ELK_PASSWORD'
fi
if [[ $elk_tls != On && -n ${ELK_USERNAME:-}${ELK_CA_S3_URI:-}${ELK_CA_SHA256:-} ]]; then
  fail 'ELK credentials and custom CA require an HTTPS ELK_ADDRESS'
fi

umask 077
runtime_dir=$(mktemp -d /tmp/monitor-sidecar.XXXXXX)
children=()
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

ca_file=
download_ca
mkdir -p /app/monitor/data/fluent-bit
export SIDECAR_LOG_GLOB=$log_glob
config=$runtime_dir/fluent-bit.conf
write_fluent_bit_config "$config"

log "starting Fluent Bit for $log_glob -> $elk_host:$elk_port"
/usr/bin/fluent-bit -c "$config" &
children+=("$!")
/bin/node_exporter "$@" &
children+=("$!")

wait -n "${children[@]}" || fail 'Fluent Bit or node_exporter exited with an error'
fail 'Fluent Bit or node_exporter stopped unexpectedly'

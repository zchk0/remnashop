FROM ghcr.io/zchk0/remnashop@sha256:5d75318ec56cfdf2a528e4ebac9d04063daca6a318ef7f987cba24cd7143a881
WORKDIR /opt/remnashop
COPY migration/tobevpn/ ./pilot_tobevpn/
CMD ["uvicorn", "pilot_tobevpn.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8010", "--no-access-log"]

# Image dùng chung cho mọi service cấy (DOT_DU_LIEU_MOI.md mục 2). Build NGAY TRÊN VM ARM
# (tự ra arm64) rồi `kind load docker-image kltn-synth:1` — xem build.sh.
# Ngữ cảnh build = infra/synthetic/ (cần build/ do codegen.py sinh trước, và build/demo.proto).
FROM python:3.12-slim AS stubs
RUN pip install --no-cache-dir grpcio-tools==1.66.1
COPY build/demo.proto /protos/demo.proto
RUN mkdir /out && python -m grpc_tools.protoc -I/protos --python_out=/out --grpc_python_out=/out /protos/demo.proto

FROM python:3.12-slim
RUN pip install --no-cache-dir requests==2.32.3 grpcio==1.66.1 protobuf==5.27.2 redis==5.0.8 "psycopg[binary]==3.2.3"
# Stub OB + runtime harness + lịch: NGOÀI /app/src (Tầng 2 chỉ đọc source dưới src/)
COPY --from=stubs /out /opt/synth-harness/ob_stubs
COPY runtime/ /opt/synth-harness/
COPY build/plans /opt/synth-harness/plans
COPY build/src /app/src
ENV PYTHONPATH=/opt/synth-harness:/opt/synth-harness/ob_stubs \
    PYTHONUNBUFFERED=1 \
    SYNTH_HARNESS_DIR=/opt/synth-harness/plans

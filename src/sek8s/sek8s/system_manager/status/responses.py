"""Status submodule: API response models (JSON-serializable)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    status: str = Field(..., description="Health status", examples=["ok"])


class ServiceInfo(BaseModel):
    id: str = Field(..., description="Service identifier")
    unit: str = Field(..., description="Systemd unit name")
    description: str = Field(..., description="Service description")


class ServicesListResponse(BaseModel):
    services: List[ServiceInfo] = Field(..., description="List of available services")


class ServiceStatus(BaseModel):
    load_state: Optional[str] = Field(None, description="Systemd LoadState")
    active_state: Optional[str] = Field(None, description="Systemd ActiveState")
    sub_state: Optional[str] = Field(None, description="Systemd SubState")
    unit_file_state: Optional[str] = Field(None, description="Systemd UnitFileState")
    main_pid: Optional[str] = Field(None, description="Main process PID")
    exit_code: Optional[str] = Field(None, description="Exit code type")
    exit_status: Optional[str] = Field(None, description="Exit status value")


class ServiceStatusResponse(BaseModel):
    service: ServiceInfo
    status: Optional[ServiceStatus] = Field(None, description="Service status details")
    healthy: bool = Field(..., description="Whether service is healthy")
    error: Optional[Dict[str, Any]] = Field(
        None, description="Error details if status check failed"
    )


class ServiceLogsResponse(BaseModel):
    service: Dict[str, str] = Field(..., description="Service identifier and unit")
    requested_lines: int = Field(..., description="Number of log lines requested")
    returned_lines: int = Field(..., description="Number of log lines returned")
    stdout_truncated: bool = Field(
        ..., description="Whether the byte cap stopped the read before the line count"
    )
    older_cursor: Optional[str] = Field(
        None,
        description="Pass as `before` for the entries just older than these; "
        "absent when there are none",
    )
    logs: List[str] = Field(..., description="Log entries, oldest first")


class NvidiaSmiResponse(BaseModel):
    command: List[str] = Field(..., description="Command executed")
    exit_code: int = Field(..., description="Command exit code")
    stdout: str = Field(..., description="Standard output")
    stderr: str = Field(..., description="Standard error")
    stdout_lines: List[str] = Field(..., description="Standard output split into lines")
    stderr_lines: List[str] = Field(..., description="Standard error split into lines")
    stdout_truncated: bool = Field(..., description="Whether stdout was truncated")
    stderr_truncated: bool = Field(..., description="Whether stderr was truncated")
    detail: bool = Field(..., description="Whether detailed output was requested")
    gpu: str = Field(..., description="GPU index or 'all'")
    status: str = Field(..., description="Status of the command", examples=["ok"])


class OverviewResponse(BaseModel):
    status: str = Field(..., description="Overall system status", examples=["ok"])
    services: List[ServiceStatusResponse] = Field(
        ..., description="Status of all monitored services"
    )
    gpu: NvidiaSmiResponse = Field(..., description="GPU status from nvidia-smi")
    timestamp: str = Field(..., description="ISO 8601 timestamp of the report")


class DirectoryInfo(BaseModel):
    name: str = Field(..., description="Directory name")
    path: str = Field(..., description="Full directory path")
    size_bytes: int = Field(..., description="Total size in bytes")
    size_human: str = Field(..., description="Human-readable size")
    depth: int = Field(..., description="Depth level from root path")
    percentage: Optional[float] = Field(
        None,
        description="Percentage of consumed space under the parent path (not of filesystem capacity)",
    )


class FilesystemInfo(BaseModel):
    source: str = Field(..., description="Device or filesystem label (e.g. /dev/sda1)")
    target: str = Field(..., description="Mount point")
    total_bytes: int = Field(..., description="Total size in bytes")
    used_bytes: int = Field(..., description="Used size in bytes")
    available_bytes: int = Field(..., description="Available size in bytes")
    total_human: str = Field(..., description="Total size in human-readable format")
    used_human: str = Field(..., description="Used size in human-readable format")
    available_human: str = Field(
        ..., description="Available size in human-readable format"
    )
    used_percent: float = Field(
        ..., description="Percentage of filesystem capacity used"
    )


class DiskSpaceResponse(BaseModel):
    path: str = Field(..., description="Parent directory path")
    directories: List[DirectoryInfo] = Field(
        ..., description="List of immediate subdirectories with sizes"
    )
    total_size_bytes: int = Field(
        ..., description="Total size of all directories in bytes"
    )
    total_size_human: str = Field(
        ..., description="Total size in human-readable format"
    )
    stdout_truncated: bool = Field(..., description="Whether output was truncated")
    diagnostic_mode: bool = Field(
        False, description="Whether diagnostic mode was enabled"
    )
    max_depth: Optional[int] = Field(
        None, description="Maximum depth analyzed in diagnostic mode"
    )
    top_n: Optional[int] = Field(
        None, description="Number of top offenders shown per level"
    )
    filesystems: Optional[List[FilesystemInfo]] = Field(
        None,
        description="Filesystem capacity (one entry for path's mount, or all mounts when path is /)",
    )


class ShutdownResponse(BaseModel):
    status: str = Field(..., description="Shutdown status", examples=["initiated"])
    message: str = Field(..., description="Shutdown message")
    timestamp: str = Field(..., description="ISO 8601 timestamp of shutdown request")

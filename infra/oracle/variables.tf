variable "tenancy_ocid" {
  description = "OCID tenancy (Profile -> Tenancy). Máy tạo ở compartment gốc."
  type        = string
}

variable "region" {
  description = "Home region, vd ap-singapore-1 (Always Free chỉ ở home region)."
  type        = string
}

variable "oci_profile" {
  description = "Tên profile trong ~/.oci/config"
  type        = string
  default     = "DEFAULT"
}

variable "ssh_public_key_path" {
  type    = string
  default = "~/.ssh/kltn_oracle.pub"
}

variable "ssh_source_cidr" {
  description = "Dải IP được SSH vào. Nên đặt IP nhà bạn dạng x.x.x.x/32."
  type        = string
  default     = "0.0.0.0/0"
}

variable "ocpus" {
  type    = number
  default = 4
}

variable "memory_gb" {
  type    = number
  default = 24
}

variable "boot_volume_gb" {
  type    = number
  default = 150
}

variable "ad_index" {
  description = "Chỉ số AD (apply_retry.sh tự xoay vòng)."
  type        = number
  default     = 0
}

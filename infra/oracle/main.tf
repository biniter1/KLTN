# VM Oracle Cloud cho đợt dữ liệu mới (docs/design/DOT_DU_LIEU_MOI.md mục 4).
# Ampere A1 (ARM) 4 OCPU / 24 GB / 150 GB — nằm trong hạn mức Always Free.
# Tạo luôn mạng riêng (VCN + internet gateway + subnet công khai), chỉ mở cổng 22.
#
# Hết capacity ("Out of host capacity") là chuyện thường với A1 -> dùng ./apply_retry.sh
# (chạy lại apply mỗi 60 giây, xoay vòng các AD) thay vì `terraform apply` trực tiếp.

terraform {
  required_version = ">= 1.5"
  required_providers {
    oci = {
      source  = "oracle/oci"
      version = "~> 6.0"
    }
  }
}

provider "oci" {
  region              = var.region
  config_file_profile = var.oci_profile # đọc ~/.oci/config (API key) — xem README.md
}

data "oci_identity_availability_domains" "ads" {
  compartment_id = var.tenancy_ocid
}

# Ubuntu 22.04 mới nhất TƯƠNG THÍCH shape A1 (tức bản aarch64)
data "oci_core_images" "ubuntu" {
  compartment_id           = var.tenancy_ocid
  operating_system         = "Canonical Ubuntu"
  operating_system_version = "22.04"
  shape                    = "VM.Standard.A1.Flex"
  sort_by                  = "TIMECREATED"
  sort_order               = "DESC"
}

locals {
  ad_names = [for ad in data.oci_identity_availability_domains.ads.availability_domains : ad.name]
  ad_name  = local.ad_names[var.ad_index % length(local.ad_names)]
}

resource "oci_core_vcn" "kltn" {
  compartment_id = var.tenancy_ocid
  cidr_blocks    = ["10.0.0.0/16"]
  display_name   = "kltn-vcn"
  dns_label      = "kltn"
}

resource "oci_core_internet_gateway" "kltn" {
  compartment_id = var.tenancy_ocid
  vcn_id         = oci_core_vcn.kltn.id
  display_name   = "kltn-igw"
  enabled        = true
}

resource "oci_core_route_table" "kltn" {
  compartment_id = var.tenancy_ocid
  vcn_id         = oci_core_vcn.kltn.id
  display_name   = "kltn-rt"
  route_rules {
    destination       = "0.0.0.0/0"
    destination_type  = "CIDR_BLOCK"
    network_entity_id = oci_core_internet_gateway.kltn.id
  }
}

resource "oci_core_security_list" "kltn" {
  compartment_id = var.tenancy_ocid
  vcn_id         = oci_core_vcn.kltn.id
  display_name   = "kltn-sl"
  egress_security_rules {
    destination = "0.0.0.0/0"
    protocol    = "all"
  }
  ingress_security_rules {
    source   = var.ssh_source_cidr
    protocol = "6" # TCP
    tcp_options {
      min = 22
      max = 22
    }
  }
}

resource "oci_core_subnet" "public" {
  compartment_id             = var.tenancy_ocid
  vcn_id                     = oci_core_vcn.kltn.id
  cidr_block                 = "10.0.1.0/24"
  display_name               = "kltn-public"
  dns_label                  = "pub"
  route_table_id             = oci_core_route_table.kltn.id
  security_list_ids          = [oci_core_security_list.kltn.id]
  prohibit_public_ip_on_vnic = false
}

resource "oci_core_instance" "kltn" {
  compartment_id      = var.tenancy_ocid
  availability_domain = local.ad_name
  display_name        = "kltn-arm"
  shape               = "VM.Standard.A1.Flex"

  shape_config {
    ocpus         = var.ocpus
    memory_in_gbs = var.memory_gb
  }

  source_details {
    source_type             = "image"
    source_id               = data.oci_core_images.ubuntu.images[0].id
    boot_volume_size_in_gbs = var.boot_volume_gb
  }

  create_vnic_details {
    subnet_id        = oci_core_subnet.public.id
    assign_public_ip = true
  }

  metadata = {
    ssh_authorized_keys = trimspace(file(pathexpand(var.ssh_public_key_path)))
    user_data           = base64encode(file("${path.module}/cloud-init.yaml"))
  }

  # đổi AD giữa các lần thử không được phá máy đã tạo
  lifecycle {
    ignore_changes = [availability_domain, source_details[0].source_id]
  }
}

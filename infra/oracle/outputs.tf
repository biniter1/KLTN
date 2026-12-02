output "public_ip" {
  value = oci_core_instance.kltn.public_ip
}

output "ssh_command" {
  value = "ssh -i ${trimsuffix(var.ssh_public_key_path, ".pub")} ubuntu@${oci_core_instance.kltn.public_ip}"
}

output "availability_domain" {
  value = oci_core_instance.kltn.availability_domain
}

output "image" {
  value = data.oci_core_images.ubuntu.images[0].display_name
}

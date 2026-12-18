locals {
  security_platform = jsondecode(file("${path.module}/../../security/platform.json"))
}
variable "security_source_revision" {
  type        = string
  description = "Reviewed repository commit containing the Caddy go.sum; supplied by the infrastructure workflow."
  validation {
    condition     = can(regex("^[a-f0-9]{40}$", var.security_source_revision))
    error_message = "Security bootstrap sources must use an immutable Git commit."
  }
}
data "oci_core_image" "reviewed" {
  image_id = var.image_ocid
  lifecycle {
    postcondition {
      condition     = self.display_name == local.security_platform.oci_image_display_name && self.operating_system == local.security_platform.oci_os && self.operating_system_version == local.security_platform.oci_os_version
      error_message = "OCI_IMAGE_OCID must resolve to the reviewed Oracle Linux ARM64 platform image in security/platform.json."
    }
  }
}

locals {
  # Compress the whole cloud-config to stay below OCI metadata limits.
  cloud_init = templatefile("${path.module}/templates/cloud-init.yaml.tftpl", {
    hostname                = var.hostname
    acme_email              = var.acme_email
    secret_ocid             = oci_vault_secret.runtime.id
    deploy_helper_b64       = base64encode(file("${path.module}/../../scripts/vm_deploy.py"))
    deploy_config_b64       = base64encode(jsonencode({ hostname = var.hostname, image_repository = var.image_repository }))
    post_update_actions_b64 = base64encode(file("${path.module}/templates/home-movies-network.action"))
    host_status_b64         = base64encode(file("${path.module}/../../scripts/host_security_status.py"))
    host_installer_b64      = base64encode(file("${path.module}/../../scripts/install_security_tools.sh"))
    caddy_builder_b64       = base64encode(file("${path.module}/../../scripts/build_host_caddy.py"))
    dnf_preflight_b64       = base64encode(file("${path.module}/../../scripts/home_movies_security.py"))
    reboot_guard_b64        = base64encode(file("${path.module}/../../scripts/host_reboot_guard.py"))
    caddy_source_gz = base64gzip(jsonencode(merge(
      { for name in ["Dockerfile", "go.mod", "main.go"] : name => file("${path.module}/../../tools/caddy/${name}") },
      { "go.sum.sha256" = filesha256("${path.module}/../../tools/caddy/go.sum"),
      "go.sum.url" = "https://raw.githubusercontent.com/${trimprefix(var.image_repository, "ghcr.io/")}/${var.security_source_revision}/tools/caddy/go.sum" }
    )))
    security_install = "/usr/local/lib/home-movies-security/install_security_tools.sh"
    caddy_package    = "caddy-${local.security_platform.caddy_version}"
  })
}

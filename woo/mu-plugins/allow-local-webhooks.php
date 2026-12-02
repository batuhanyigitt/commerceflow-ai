<?php
/**
 * Plugin Name: Allow local webhook targets (DEV ONLY)
 * Description: WordPress refuses outgoing "safe" HTTP requests to local/private addresses and to ports
 *              other than 80, 443 and 8080. In a local sandbox we want WooCommerce webhooks to reach the
 *              API on http://host.docker.internal:8000. Active only when the environment type is "local".
 */

if (function_exists('wp_get_environment_type') && wp_get_environment_type() === 'local') {
    add_filter('http_request_host_is_external', '__return_true');
    add_filter('http_allowed_safe_ports', function ($ports) {
        $ports[] = 8000;
        return $ports;
    });
}

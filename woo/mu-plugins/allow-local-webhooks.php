<?php
/**
 * Plugin Name: CommerceFlow local HTTP requests (DEV ONLY)
 * Description: WordPress refuses outgoing "safe" HTTP requests to local/private addresses and to ports
 *              other than 80, 443 and 8080. In a local sandbox we want WooCommerce webhooks to reach the
 *              API on http://host.docker.internal:8000. Internal cron calls use Apache's container port.
 *              Active only when the environment type is "local".
 */

defined('ABSPATH') || exit;

if (function_exists('wp_get_environment_type') && wp_get_environment_type() === 'local') {
    add_filter('http_request_host_is_external', '__return_true');
    add_filter('http_allowed_safe_ports', function ($ports) {
        $ports[] = 8000;
        return $ports;
    });

    add_filter('cron_request', function (array $request): array {
        $request['url'] = commerceflow_local_background_url($request['url'], '/wp-cron.php');
        return $request;
    });

    add_filter('as_async_request_queue_runner_query_url', function (string $url): string {
        return commerceflow_local_background_url($url, '/wp-admin/admin-ajax.php');
    });
}

function commerceflow_local_background_url(string $url, string $expected_path): string
{
    $parts = wp_parse_url($url);
    if (($parts['scheme'] ?? '') !== 'http'
        || !in_array($parts['host'] ?? '', ['localhost', '127.0.0.1'], true)
        || ($parts['port'] ?? 0) !== 8080
        || ($parts['path'] ?? '') !== $expected_path
    ) {
        return $url;
    }

    return 'http://127.0.0.1' . $expected_path . (isset($parts['query']) ? '?' . $parts['query'] : '');
}

<?php
/**
 * Plugin Name: CommerceFlow review notes
 * Description: Lets CommerceFlow write an operator's review decision onto the order as a private note, and
 *              nothing else. WooCommerce has no "notes only" permission: its own notes API needs
 *              publish_shop_orders, which also allows creating orders and refunds. This endpoint needs only
 *              the commerceflow_write_review_notes capability, held by the "CommerceFlow note writer" role.
 *
 * POST /wp-json/commerceflow/v1/orders/<order_id>/review-notes   {"marker": "...", "note": "..."}
 *   201 {"note_id": 123, "created": true}    note added (private: the customer is not emailed)
 *   200 {"note_id": 123, "created": false}   a note with this marker already exists; nothing added
 *
 * Idempotent: CommerceFlow retries after timeouts, so a note is identified by its marker and never added twice.
 */

defined('ABSPATH') || exit;

const COMMERCEFLOW_NOTES_CAP = 'commerceflow_write_review_notes';
const COMMERCEFLOW_NOTES_ROLE = 'commerceflow_note_writer';
const COMMERCEFLOW_NOTE_MARKER = '/^\[CommerceFlow review #[1-9][0-9]{0,18}\]$/';
const COMMERCEFLOW_NOTE_MAX_BYTES = 6000; // CommerceFlow notes stay under 1,500 characters

add_action('init', function () {
    if (get_role(COMMERCEFLOW_NOTES_ROLE)) {
        return;
    }
    add_role(COMMERCEFLOW_NOTES_ROLE, 'CommerceFlow note writer', [
        'read' => true,
        COMMERCEFLOW_NOTES_CAP => true,
    ]);
});

add_action('rest_api_init', function () {
    register_rest_route('commerceflow/v1', '/orders/(?P<order_id>[0-9]+)/review-notes', [
        'methods' => 'POST',
        'callback' => 'commerceflow_add_review_note',
        'permission_callback' => function () {
            return current_user_can(COMMERCEFLOW_NOTES_CAP);
        },
        'args' => [
            'order_id' => ['type' => 'integer', 'required' => true, 'minimum' => 1],
            'marker' => ['type' => 'string', 'required' => true],
            'note' => ['type' => 'string', 'required' => true],
            'hold_order' => ['type' => 'boolean', 'default' => false],
        ],
    ]);
});

add_action('woocommerce_admin_order_data_after_order_details', 'commerceflow_render_order_review');

/**
 * Show the last CommerceFlow decision delivered to this order.
 *
 * @param WC_Order $order WooCommerce order, including HPOS orders.
 */
function commerceflow_render_order_review($order)
{
    if (!current_user_can('edit_shop_order', $order->get_id())) {
        return;
    }

    $notes = wc_get_order_notes([
        'order_id' => $order->get_id(),
        'type' => 'internal',
        'limit' => 25,
        'orderby' => 'id',
        'order' => 'DESC',
    ]);
    $summary = null;
    foreach ($notes as $note) {
        $summary = commerceflow_parse_review_note((string) $note->content);
        if ($summary !== null) {
            break;
        }
    }

    echo '<section aria-label="' . esc_attr__('CommerceFlow AI', 'commerceflow') . '">';
    echo '<h3>' . esc_html__('CommerceFlow AI', 'commerceflow') . '</h3>';
    if ($summary === null) {
        echo '<p>' . esc_html__('No CommerceFlow decision found in the latest 25 private notes.', 'commerceflow') . '</p>';
        echo '</section>';
        return;
    }

    $decisions = ['Approved' => __('Approved', 'commerceflow'), 'Rejected' => __('Rejected', 'commerceflow')];
    $actions = [
        'approve' => __('Approve', 'commerceflow'),
        'request_info' => __('Request more information', 'commerceflow'),
        'hold' => __('Hold', 'commerceflow'),
        'escalate' => __('Escalate', 'commerceflow'),
    ];
    $risks = ['low' => __('Low', 'commerceflow'), 'medium' => __('Medium', 'commerceflow'), 'high' => __('High', 'commerceflow')];
    echo '<dl>';
    echo '<dt>' . esc_html__('Operator decision', 'commerceflow') . '</dt><dd>' . esc_html($decisions[$summary['decision']]) . '</dd>';
    if (isset($actions[$summary['action']])) {
        echo '<dt>' . esc_html__('AI recommendation', 'commerceflow') . '</dt><dd>' . esc_html($actions[$summary['action']]) . '</dd>';
    }
    if (isset($risks[$summary['risk']])) {
        echo '<dt>' . esc_html__('AI risk level', 'commerceflow') . '</dt><dd>' . esc_html($risks[$summary['risk']]) . '</dd>';
    }
    echo '<dt>' . esc_html__('Synced to WooCommerce', 'commerceflow') . '</dt><dd>' . esc_html(wc_format_datetime($note->date_created)) . '</dd>';
    echo '</dl>';

    $dashboard = defined('COMMERCEFLOW_DASHBOARD_URL') ? COMMERCEFLOW_DASHBOARD_URL : '';
    if ($dashboard === '' && wp_get_environment_type() === 'local') {
        $dashboard = 'http://127.0.0.1:3000';
    }
    $url = $dashboard ? esc_url(rtrim($dashboard, '/') . '/reviews/' . $summary['id'], ['http', 'https']) : '';
    if ($url !== '') {
        echo '<p><a href="' . $url . '">' . esc_html__('Open review in CommerceFlow', 'commerceflow') . '</a></p>';
    }
    echo '</section>';
}

/**
 * Read the structured header before free-form operator text.
 *
 * @return array{id: string, decision: string, action: string, risk: string}|null
 */
function commerceflow_parse_review_note(string $note): ?array
{
    $pattern = '/\A\[CommerceFlow review #([1-9][0-9]{0,18})\] (Approved|Rejected) by [^\r\n]* on '
        . '[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2} UTC\.\R'
        . '(?:AI suggestion: (approve|request_info|hold|escalate)\.\R)?'
        . '(?:AI risk level: (low|medium|high)\.\R)?Reason:/';
    if (!preg_match($pattern, $note, $parts)) {
        return null;
    }
    return ['id' => $parts[1], 'decision' => $parts[2], 'action' => $parts[3] ?? '', 'risk' => $parts[4] ?? ''];
}

/**
 * @param WP_REST_Request $request
 * @return WP_REST_Response|WP_Error
 */
function commerceflow_add_review_note($request)
{
    if (!function_exists('wc_get_order')) {
        return new WP_Error('commerceflow_woocommerce_inactive', 'WooCommerce is not active.', ['status' => 503]);
    }

    $marker = (string) $request['marker'];
    $note = sanitize_textarea_field((string) $request['note']);
    $hold = (bool) $request['hold_order'];
    if (!preg_match(COMMERCEFLOW_NOTE_MARKER, $marker)) {
        return new WP_Error('commerceflow_bad_marker', 'The marker must look like [CommerceFlow review #123].', ['status' => 400]);
    }
    if (strpos($note, $marker) !== 0 || strlen($note) > COMMERCEFLOW_NOTE_MAX_BYTES) {
        return new WP_Error('commerceflow_bad_note', 'The note must start with its marker and be at most 6000 bytes.', ['status' => 400]);
    }

    $summary = $hold ? commerceflow_parse_review_note($note) : null;
    if ($hold && ($summary === null || $summary['decision'] !== 'Rejected')) {
        return new WP_Error('commerceflow_hold_requires_rejection', 'A hold requires a rejection note.', ['status' => 400]);
    }

    $order = wc_get_order((int) $request['order_id']);
    if (!$order || $order->get_type() !== 'shop_order') {
        return new WP_Error('commerceflow_order_not_found', 'Order not found.', ['status' => 404]);
    }

    foreach (wc_get_order_notes(['order_id' => $order->get_id()]) as $existing) {
        if (strpos((string) $existing->content, $marker) === 0) {
            return new WP_REST_Response([
                'note_id' => (int) $existing->id, 'created' => false,
                'order_status' => $order->get_status(), 'hold_acknowledged' => $hold,
            ], 200);
        }
    }

    if ($hold && $order->has_status(['pending', 'processing'])) {
        $order->update_meta_data('commerceflow_hold_review_id', $summary['id']);
        add_filter('woocommerce_email_enabled_customer_on_hold_order', '__return_false', PHP_INT_MAX);
        try {
            $updated = $order->update_status('on-hold', '', false);
        } finally {
            remove_filter('woocommerce_email_enabled_customer_on_hold_order', '__return_false', PHP_INT_MAX);
        }
        if (!$updated) {
            return new WP_Error('commerceflow_hold_failed', 'Could not put the order on hold.', ['status' => 503]);
        }
    }

    // false: a private note for the shop's staff. A customer note would email the customer.
    $note_id = $order->add_order_note($note, false);
    if (!$note_id) {
        return new WP_Error('commerceflow_note_failed', 'Could not add the note.', ['status' => 500]);
    }
    return new WP_REST_Response([
        'note_id' => (int) $note_id, 'created' => true,
        'order_status' => $order->get_status(), 'hold_acknowledged' => $hold,
    ], 201);
}

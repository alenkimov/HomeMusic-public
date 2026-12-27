import UIKit

struct SearchBarSyncPayload {
    var visible: Bool
    var text: String
    var placeholder: String
    var count: Int?
    var closable: Bool
    var dockOffset: CGFloat
    var focus: Bool = false
    var selectAll: Bool = true
}

final class LiquidGlassSearchBar: UIView, UITextFieldDelegate {
    private let barHeight: CGFloat = 46.0
    private let accentColor = UIColor(red: 66.0 / 255.0, green: 214.0 / 255.0, blue: 117.0 / 255.0, alpha: 1.0)
    private let keyboardMatchedGlassTint = UIColor(red: 58.0 / 255.0, green: 58.0 / 255.0, blue: 64.0 / 255.0, alpha: 0.34)

    private var containerEffectView: UIVisualEffectView!
    private var pillEffectView: UIVisualEffectView!
    private var closeEffectView: UIVisualEffectView!

    private let searchIconView = UIImageView()
    private let textField = UITextField()
    private let countLabel = UILabel()
    private let clearButton = UIButton(type: .system)
    private let closeButton = UIButton(type: .system)

    private var closeWidthConstraint: NSLayoutConstraint!
    private var pillTrailingToCloseConstraint: NSLayoutConstraint!
    private var pillTrailingToEdgeConstraint: NSLayoutConstraint!

    private(set) var isRequestedVisible = false
    private var isClosable = false
    private var lastSentText = ""
    private var suppressEditingCallback = false
    private var pendingFocusSelectAll: Bool?

    var onTextChange: ((String) -> Void)?
    var onSubmit: ((String) -> Void)?
    var onClose: (() -> Void)?
    var onFocusChange: ((Bool) -> Void)?

    var isEditing: Bool {
        textField.isFirstResponder
    }

    override init(frame: CGRect) {
        super.init(frame: frame)
        setupHierarchy()
    }

    required init?(coder: NSCoder) {
        super.init(coder: coder)
        setupHierarchy()
    }

    deinit {
        NotificationCenter.default.removeObserver(self)
    }

    private func setupHierarchy() {
        translatesAutoresizingMaskIntoConstraints = false
        backgroundColor = .clear
        // Keep alpha permanently at 1.0 so CABackdropLayer / UIGlassEffect never falls back to a flat black offscreen pass.
        isHidden = true
        alpha = 1.0

        containerEffectView = UIVisualEffectView(effect: nil)
        pillEffectView = UIVisualEffectView(effect: nil)
        closeEffectView = UIVisualEffectView(effect: nil)
        configureGlassMaterials()

        NotificationCenter.default.addObserver(
            self,
            selector: #selector(handleReduceTransparencyChanged),
            name: UIAccessibility.reduceTransparencyStatusDidChangeNotification,
            object: nil
        )

        overrideUserInterfaceStyle = .dark
        containerEffectView.translatesAutoresizingMaskIntoConstraints = false
        pillEffectView.translatesAutoresizingMaskIntoConstraints = false
        closeEffectView.translatesAutoresizingMaskIntoConstraints = false

        addSubview(containerEffectView)
        containerEffectView.contentView.addSubview(pillEffectView)
        containerEffectView.contentView.addSubview(closeEffectView)

        let iconCfg = UIImage.SymbolConfiguration(pointSize: 16.5, weight: .medium)
        searchIconView.image = UIImage(systemName: "magnifyingglass", withConfiguration: iconCfg)
        searchIconView.tintColor = UIColor(white: 0.72, alpha: 1.0)
        searchIconView.contentMode = .scaleAspectFit
        searchIconView.translatesAutoresizingMaskIntoConstraints = false
        searchIconView.setContentHuggingPriority(.required, for: .horizontal)
        searchIconView.setContentCompressionResistancePriority(.required, for: .horizontal)

        textField.delegate = self
        textField.translatesAutoresizingMaskIntoConstraints = false
        textField.font = .systemFont(ofSize: 16.5, weight: .regular)
        textField.textColor = UIColor(white: 0.97, alpha: 1.0)
        textField.tintColor = accentColor
        textField.keyboardAppearance = .dark
        textField.returnKeyType = .search
        textField.autocorrectionType = .no
        textField.autocapitalizationType = .none
        textField.spellCheckingType = .no
        textField.smartQuotesType = .no
        textField.smartDashesType = .no
        textField.clearButtonMode = .never
        textField.addTarget(self, action: #selector(handleEditingChanged), for: .editingChanged)
        textField.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        textField.setContentHuggingPriority(.defaultLow, for: .horizontal)

        countLabel.translatesAutoresizingMaskIntoConstraints = false
        countLabel.font = .monospacedDigitSystemFont(ofSize: 12.5, weight: .medium)
        countLabel.textColor = UIColor(white: 0.65, alpha: 1.0)
        countLabel.isHidden = true
        countLabel.setContentHuggingPriority(.required, for: .horizontal)
        countLabel.setContentCompressionResistancePriority(.required, for: .horizontal)

        let clearCfg = UIImage.SymbolConfiguration(pointSize: 15, weight: .semibold)
        clearButton.setImage(UIImage(systemName: "xmark.circle.fill", withConfiguration: clearCfg), for: .normal)
        clearButton.tintColor = UIColor(white: 0.62, alpha: 1.0)
        clearButton.translatesAutoresizingMaskIntoConstraints = false
        clearButton.accessibilityLabel = "Очистить поиск"
        clearButton.isHidden = true
        clearButton.addTarget(self, action: #selector(handleClearTapped), for: .touchUpInside)

        let pillStack = UIStackView(arrangedSubviews: [searchIconView, textField, countLabel, clearButton])
        pillStack.translatesAutoresizingMaskIntoConstraints = false
        pillStack.axis = .horizontal
        pillStack.alignment = .center
        pillStack.spacing = 8.0
        pillStack.setCustomSpacing(4.0, after: countLabel)
        pillEffectView.contentView.addSubview(pillStack)

        let closeCfg = UIImage.SymbolConfiguration(pointSize: 16.5, weight: .semibold)
        closeButton.setImage(UIImage(systemName: "xmark", withConfiguration: closeCfg), for: .normal)
        closeButton.tintColor = UIColor(white: 0.95, alpha: 1.0)
        closeButton.translatesAutoresizingMaskIntoConstraints = false
        closeButton.accessibilityLabel = "Закрыть поиск"
        closeButton.addTarget(self, action: #selector(handleCloseTapped), for: .touchUpInside)
        closeEffectView.contentView.addSubview(closeButton)

        closeWidthConstraint = closeEffectView.widthAnchor.constraint(equalToConstant: barHeight)
        pillTrailingToCloseConstraint = pillEffectView.trailingAnchor.constraint(equalTo: closeEffectView.leadingAnchor, constant: -8.0)
        pillTrailingToEdgeConstraint = pillEffectView.trailingAnchor.constraint(equalTo: containerEffectView.contentView.trailingAnchor, constant: -12.0)
        pillTrailingToEdgeConstraint.isActive = false

        NSLayoutConstraint.activate([
            heightAnchor.constraint(equalToConstant: barHeight + 8.0),

            containerEffectView.topAnchor.constraint(equalTo: topAnchor),
            containerEffectView.bottomAnchor.constraint(equalTo: bottomAnchor),
            containerEffectView.leadingAnchor.constraint(equalTo: leadingAnchor),
            containerEffectView.trailingAnchor.constraint(equalTo: trailingAnchor),

            pillEffectView.leadingAnchor.constraint(equalTo: containerEffectView.contentView.leadingAnchor, constant: 12.0),
            pillEffectView.centerYAnchor.constraint(equalTo: containerEffectView.contentView.centerYAnchor),
            pillEffectView.heightAnchor.constraint(equalToConstant: barHeight),
            pillTrailingToCloseConstraint,

            closeEffectView.trailingAnchor.constraint(equalTo: containerEffectView.contentView.trailingAnchor, constant: -12.0),
            closeEffectView.centerYAnchor.constraint(equalTo: containerEffectView.contentView.centerYAnchor),
            closeEffectView.heightAnchor.constraint(equalToConstant: barHeight),
            closeWidthConstraint,

            pillStack.leadingAnchor.constraint(equalTo: pillEffectView.contentView.leadingAnchor, constant: 14.0),
            pillStack.trailingAnchor.constraint(equalTo: pillEffectView.contentView.trailingAnchor, constant: -8.0),
            pillStack.topAnchor.constraint(equalTo: pillEffectView.contentView.topAnchor),
            pillStack.bottomAnchor.constraint(equalTo: pillEffectView.contentView.bottomAnchor),

            searchIconView.widthAnchor.constraint(equalToConstant: 20.0),
            searchIconView.heightAnchor.constraint(equalToConstant: 20.0),

            clearButton.widthAnchor.constraint(equalToConstant: 32.0),
            clearButton.heightAnchor.constraint(equalToConstant: 32.0),

            closeButton.topAnchor.constraint(equalTo: closeEffectView.contentView.topAnchor),
            closeButton.bottomAnchor.constraint(equalTo: closeEffectView.contentView.bottomAnchor),
            closeButton.leadingAnchor.constraint(equalTo: closeEffectView.contentView.leadingAnchor),
            closeButton.trailingAnchor.constraint(equalTo: closeEffectView.contentView.trailingAnchor),
        ])
    }

    private func configureGlassMaterials() {
        if #available(iOS 26.0, *), !UIAccessibility.isReduceTransparencyEnabled {
            let groupEffect = UIGlassContainerEffect()
            groupEffect.spacing = 10.0
            containerEffectView.effect = groupEffect

            let pillGlass = UIGlassEffect(style: .regular)
            pillGlass.isInteractive = true
            pillGlass.tintColor = keyboardMatchedGlassTint
            pillEffectView.effect = pillGlass
            pillEffectView.clipsToBounds = false
            pillEffectView.layer.cornerRadius = 0
            pillEffectView.layer.borderWidth = 0
            pillEffectView.cornerConfiguration = .capsule()

            let closeGlass = UIGlassEffect(style: .regular)
            closeGlass.isInteractive = true
            closeGlass.tintColor = keyboardMatchedGlassTint
            closeEffectView.effect = closeGlass
            closeEffectView.clipsToBounds = false
            closeEffectView.layer.cornerRadius = 0
            closeEffectView.layer.borderWidth = 0
            closeEffectView.cornerConfiguration = .capsule()
        } else {
            containerEffectView.effect = nil

            pillEffectView.effect = UIBlurEffect(style: .systemChromeMaterialDark)
            pillEffectView.layer.cornerRadius = barHeight * 0.5
            pillEffectView.layer.cornerCurve = .continuous
            pillEffectView.clipsToBounds = true
            pillEffectView.layer.borderWidth = 0.5
            pillEffectView.layer.borderColor = UIColor(white: 1.0, alpha: 0.18).cgColor

            closeEffectView.effect = UIBlurEffect(style: .systemChromeMaterialDark)
            closeEffectView.layer.cornerRadius = barHeight * 0.5
            closeEffectView.layer.cornerCurve = .continuous
            closeEffectView.clipsToBounds = true
            closeEffectView.layer.borderWidth = 0.5
            closeEffectView.layer.borderColor = UIColor(white: 1.0, alpha: 0.18).cgColor
        }
    }

    @objc private func handleReduceTransparencyChanged() {
        configureGlassMaterials()
    }

    func applySync(_ payload: SearchBarSyncPayload) {
        isRequestedVisible = payload.visible
        isClosable = payload.closable

        textField.attributedPlaceholder = NSAttributedString(
            string: payload.placeholder,
            attributes: [.foregroundColor: UIColor(white: 0.64, alpha: 1.0)]
        )

        let currentText = textField.text ?? ""
        if currentText != payload.text {
            let hasActiveComposition = textField.markedTextRange != nil
            if !hasActiveComposition || payload.text.isEmpty {
                suppressEditingCallback = true
                textField.text = payload.text
                lastSentText = payload.text
                suppressEditingCallback = false
            }
        }

        let activeText = (textField.text ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        clearButton.isHidden = (textField.text ?? "").isEmpty
        if !activeText.isEmpty, let count = payload.count, count >= 0 {
            countLabel.text = "\(count)"
            countLabel.isHidden = false
        } else {
            countLabel.isHidden = true
        }

        if payload.visible {
            isHidden = false
            alpha = 1.0
            let queuedSelectAll = pendingFocusSelectAll
            pendingFocusSelectAll = nil
            if payload.focus || queuedSelectAll != nil {
                let shouldSelect = payload.focus ? payload.selectAll : (queuedSelectAll ?? true)
                focusFieldNow(selectAll: shouldSelect)
            } else {
                updateCloseButtonVisibility(animated: false)
            }
        } else {
            pendingFocusSelectAll = nil
            if textField.isFirstResponder {
                textField.resignFirstResponder()
            }
            isHidden = true
        }
    }

    func focusField(selectAll: Bool) {
        guard isRequestedVisible else {
            pendingFocusSelectAll = selectAll
            return
        }
        focusFieldNow(selectAll: selectAll)
    }

    private func focusFieldNow(selectAll: Bool) {
        if isHidden {
            isHidden = false
        }
        alpha = 1.0
        if !textField.isFirstResponder {
            textField.becomeFirstResponder()
        }
        if selectAll, let txt = textField.text, !txt.isEmpty {
            textField.selectAll(nil)
        }
        updateCloseButtonVisibility(animated: true)
    }

    func dismissKeyboardIfNeeded() {
        if textField.isFirstResponder {
            textField.resignFirstResponder()
        }
    }

    private func updateCloseButtonVisibility(animated: Bool) {
        let shouldShowClose = isClosable || textField.isFirstResponder
        let currentlyShowing = pillTrailingToCloseConstraint.isActive && !closeEffectView.isHidden
        guard shouldShowClose != currentlyShowing else { return }

        closeEffectView.alpha = 1.0
        if shouldShowClose {
            closeEffectView.isHidden = false
            pillTrailingToEdgeConstraint.isActive = false
            pillTrailingToCloseConstraint.isActive = true
        } else {
            pillTrailingToCloseConstraint.isActive = false
            pillTrailingToEdgeConstraint.isActive = true
        }

        if animated {
            UIView.animate(withDuration: 0.22, delay: 0, usingSpringWithDamping: 0.86, initialSpringVelocity: 0.2, options: [.allowUserInteraction]) {
                self.containerEffectView.contentView.layoutIfNeeded()
            } completion: { _ in
                let stillShow = self.isClosable || self.textField.isFirstResponder
                if !stillShow {
                    self.closeEffectView.isHidden = true
                }
            }
        } else {
            containerEffectView.contentView.layoutIfNeeded()
            if !shouldShowClose {
                closeEffectView.isHidden = true
            }
        }
    }

    @objc private func handleEditingChanged() {
        guard !suppressEditingCallback else { return }
        let next = textField.text ?? ""
        clearButton.isHidden = next.isEmpty
        if next.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            countLabel.isHidden = true
        }
        guard next != lastSentText else { return }
        lastSentText = next
        onTextChange?(next)
    }

    @objc private func handleClearTapped() {
        suppressEditingCallback = true
        textField.text = ""
        lastSentText = ""
        suppressEditingCallback = false
        clearButton.isHidden = true
        countLabel.isHidden = true
        onTextChange?("")
        if !textField.isFirstResponder {
            textField.becomeFirstResponder()
        }
    }

    @objc private func handleCloseTapped() {
        if isClosable {
            if textField.isFirstResponder {
                textField.resignFirstResponder()
            }
            onClose?()
        } else {
            if textField.isFirstResponder {
                textField.resignFirstResponder()
            } else if !(textField.text ?? "").isEmpty {
                suppressEditingCallback = true
                textField.text = ""
                lastSentText = ""
                suppressEditingCallback = false
                clearButton.isHidden = true
                countLabel.isHidden = true
                onTextChange?("")
            }
            updateCloseButtonVisibility(animated: true)
        }
    }

    func textFieldDidBeginEditing(_ textField: UITextField) {
        updateCloseButtonVisibility(animated: true)
        onFocusChange?(true)
    }

    func textFieldDidEndEditing(_ textField: UITextField) {
        updateCloseButtonVisibility(animated: true)
        onFocusChange?(false)
    }

    func textFieldShouldReturn(_ textField: UITextField) -> Bool {
        let current = textField.text ?? ""
        textField.resignFirstResponder()
        onSubmit?(current)
        return true
    }
}
